"""Tests for the v2 additions: vectorised causal signals, simulator, reference rule sets, portfolio
cap, gate, ML meta-labelling + guard, share sizing, durable state (SQLite trades + Postgres mirror),
perp engine (cap, funding, restart), universe filtering."""
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from test_engine import cfg, synthetic  # noqa: E402
from spreadgrid.brokers.paper import PaperBroker  # noqa: E402
from spreadgrid.journal import Journal  # noqa: E402
from spreadgrid.signals import RollingSpread, fast_snapshot, fast_z  # noqa: E402
from spreadgrid import vector as V  # noqa: E402


def daily(n=900, seed=3, beta=1.5, kappa=0.05, noise=0.01):
    df = synthetic(n=n, beta=beta, seed=seed, kappa=kappa, noise=noise)
    df.index = pd.bdate_range("2015-01-01", periods=n)
    return df


# ------------------------------------------------------------------ signals
def test_vector_spread_matches_engine_rolling_spread():
    df = daily(500)
    s = V.rolling_spread(df.MU, df.QQQ, 60)
    m = RollingSpread(60, 1)
    rows = []
    for a, b in df[["MU", "QQQ"]].to_numpy():
        st = m.update(a, [b])
        rows.append((st.z, st.beta))
    e = pd.DataFrame(rows, index=df.index, columns=["z", "beta"]).dropna()
    j = e.join(s[["z", "beta"]].rename(columns={"z": "zv", "beta": "bv"})).dropna()
    assert len(j) > 300
    assert np.allclose(j.beta, j.bv, atol=1e-9)                       # identical hedge ratio
    assert j.z.corr(j.zv) > 0.999                                      # z: 60 vs 61-bar window only


@pytest.mark.parametrize("method", ["ols", "kalman", "distance", "ou", "diag"])
def test_signals_never_use_future_data(method):
    df = daily(700)
    cut = 500
    fut = df.copy()
    fut.iloc[cut:, :] = fut.iloc[cut:, :].to_numpy() * np.exp(np.random.default_rng(9).normal(0, .2, (len(df) - cut, 3)))

    def build(d):
        if method == "ou":
            return V.ou_sscore(d.MU, d.QQQ, 60)
        if method == "diag":
            return V.add_diagnostics(V.rolling_spread(d.MU, d.QQQ, 120), 120, 21)
        return V.rolling_spread(d.MU, d.QQQ, 120, method=method)
    a, b = build(df), build(fut)
    cols = [c for c in a.columns if c not in ("px", "hpx")]
    pd.testing.assert_frame_equal(a[cols].iloc[:cut], b[cols].iloc[:cut])


def test_snapshot_from_history_matches_fast_snapshot():
    from spreadgrid.perp_live import snapshot_from_history
    df = synthetic(n=400)
    m = RollingSpread(60, 1)
    for _, r in df.iterrows():
        m.update(r.MU, [r.QQQ])
    a = fast_snapshot(m)
    b = snapshot_from_history(df.MU.to_numpy(), df.QQQ.to_numpy(), 60, 60)
    assert np.allclose(a["coef"], b["coef"]) and a["beta"] == pytest.approx(b["beta"], rel=1e-9)
    for k in (0.9, 1.1):
        za = fast_z(a, df.MU.iloc[-1] * k, [df.QQQ.iloc[-1]])
        zb = fast_z(b, df.MU.iloc[-1] * k, [df.QQQ.iloc[-1]])
        assert za == pytest.approx(zb, abs=0.05)                     # zwin 60 vs 61 spreads


# ------------------------------------------------------------------ simulator
def toy_sig(z, px=None, hpx=None):
    n = len(z)
    idx = pd.bdate_range("2020-01-01", periods=n)
    return pd.DataFrame({"z": z, "beta": 1.0, "px": px if px is not None else np.full(n, 100.0),
                         "hpx": hpx if hpx is not None else np.full(n, 400.0)}, index=idx)


def test_next_close_fill_and_share_sizing():
    z = np.array([0, 0, 1.2, 1.3, 1.1, 0.4, 0.2, 0.1])
    px = np.array([100, 100, 100, 110, 120, 120, 130, 130.0])
    r = V.simulate(toy_sig(z, px), V.Rules(), V.Sizing("shares", 1, 1), V.Costs(slippage_bps=0, commission_per_share=0, commission_min=0, borrow_annual=0))
    assert list(r["signal"]) == [0, 0, 1, 1, 1, 0, 0, 0]
    assert list(r["q_t"]) == [0, 0, 0, 1, 1, 1, 0, 0]                 # filled one bar after the signal
    assert list(r["q_h"]) == [0, 0, 0, -1, -1, -1, 0, 0]              # 1 stock : 1 QQQ
    # entered at 110 (bar 3 close), exited at 130 (bar 6 close): +20 on 1 share
    assert r["pnl"].sum() == pytest.approx(20.0)
    assert r["trades"].iloc[0].pnl == pytest.approx(20.0)


def test_costs_borrow_and_funding_charged():
    z = np.array([0, 1.5, 1.5, 1.5, 0.0, 0.0])
    sig = toy_sig(z)
    no = V.simulate(sig, V.Rules(), V.Sizing("notional", unit_notional=10_000), V.Costs(0, 0, 0, 0, 0))
    c = V.Costs(slippage_bps=5, fee_bps=0, commission_per_share=0.005, commission_min=1.0, borrow_annual=0)
    yes = V.simulate(sig, V.Rules(), V.Sizing("notional", unit_notional=10_000), c)
    assert no["pnl"].sum() == 0
    # 2 legs x 2 sides: 5 bp of $10k each + $1 minimum commission per order
    assert yes["pnl"].sum() == pytest.approx(-(4 * 10_000 * 5e-4 + 4 * 1.0))
    perp = V.simulate(sig, V.Rules(), V.Sizing("notional", unit_notional=10_000), V.Costs.perps())
    assert perp["pnl"].sum() < 0


def test_reversion_asymmetric_exit_and_stop():
    r = V.Rules(mode="reversion", side="both", entry_z=1.25, exit_z=0.5, exit_z_short=0.75, stop_z=3.0)
    z = np.array([0, 1.3, 1.0, 0.8, 0.7, -1.3, -0.6, -0.4, 0, 1.3, 3.2, 0])
    d = V.simulate(toy_sig(z), r)["signal"].to_numpy()
    assert list(d) == [0, -1, -1, -1, 0, 1, 1, 0, 0, -1, 0, 0]


def test_cap_open_pairs_no_late_entries():
    idx = pd.bdate_range("2021-01-01", periods=6)
    sigs = {"A": pd.Series([1, 1, 1, 0, 0, 0], idx, dtype=float),
            "B": pd.Series([0, 1, 1, 1, 1, 0], idx, dtype=float),
            "C": pd.Series([0, 0, 0, 0, 1, 1], idx, dtype=float)}
    out = V.cap_open_pairs(sigs, 1)
    assert list(out["A"]) == [1, 1, 1, 0, 0, 0]
    assert list(out["B"]) == [0, 0, 0, 0, 0, 0]                       # blocked; never enters late
    assert list(out["C"]) == [0, 0, 0, 0, 1, 1]
    tot = sum(s for s in out.values())
    assert tot.max() <= 1


def test_rolling_gate_uses_only_prior_years():
    idx = pd.bdate_range("2010-01-01", "2016-12-31")
    good = pd.Series(np.random.default_rng(1).normal(10, 50, len(idx)), idx)
    bad = good.copy()
    bad.loc["2016"] = -1000.0                                        # a disaster in 2016 ...
    m = V.rolling_gate_mask(pd.DataFrame({"g": good, "b": bad}))
    assert m.loc["2016", "b"].all()                                  # ... cannot block 2016 itself
    assert not m.loc["2012", "g"].any() and m.loc["2014", "g"].all()  # needs 3 years of record


def test_reference_rule_sets_run():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "research"))
    import baselines_walkforward as B
    df = daily(900)
    for fam, variants in B.families().items():
        sk, rules, sz = variants[0]
        s = B.build_signal(sk, df.MU, df.QQQ)
        r = V.simulate(s, rules, V.Sizing(sz))
        assert np.isfinite(r["pnl"].sum()), fam


# ------------------------------------------------------------------ ML
def test_triple_barrier_and_purged_walk_forward():
    from spreadgrid.ml import FEATURES, features, purged_walk_forward, triple_barrier
    df = daily(1500)
    s = V.add_diagnostics(V.rolling_spread(df.MU, df.QQQ, 120), 120)
    ent = s.index[300::15]
    lab = triple_barrier(s, ent, horizon=20)
    assert set(lab.label.unique()) <= {0, 1} and (lab.t1 > lab.index).all()
    f = features(s, df.QQQ, df.IEF).reindex(lab.index)
    assert list(f.columns) == FEATURES
    seen = {}

    import spreadgrid.ml as M
    real = M.make_model

    class Spy:
        def __init__(self, kind):
            self.m = real(kind)

        def fit(self, X, y):
            seen.setdefault("max_train_t1", []).append(lab.t1.loc[X.index].max())
            self.m.fit(X, y)
            return self

        def predict_proba(self, X):
            return self.m.predict_proba(X)
    M.make_model = Spy
    try:
        years = sorted(set(lab.index.year))[-2:]
        p = purged_walk_forward(f, lab.label, lab.t1, years, "logit", embargo_days=20, min_train=20)
    finally:
        M.make_model = real
    for y, t in zip(years, seen["max_train_t1"]):
        assert t < pd.Timestamp(f"{y}-01-01") - pd.Timedelta(days=20)  # purged + embargoed
    assert p.notna().any()


def test_meta_model_registry_and_guard(tmp_path):
    from spreadgrid.ml import FEATURES, LiveGuard, MetaModel
    rng = np.random.default_rng(0)
    X = pd.DataFrame(rng.normal(size=(400, len(FEATURES))), columns=FEATURES,
                     index=pd.bdate_range("2020-01-01", periods=400))
    y = pd.Series((X.z + rng.normal(0, .5, 400) > 0).astype(int), X.index)
    m = MetaModel("logit").fit(X, y)
    m.save(tmp_path)
    m2 = MetaModel.load(tmp_path)
    assert m2.version == m.version and abs(m2.proba(X.iloc[[0]]) - m.proba(X.iloc[[0]])) < 1e-12
    reg = json.load(open(tmp_path / "registry.json"))
    assert reg["active"] == m.version and reg["versions"][0]["n_train"] == 400
    g = LiveGuard(min_n=10)
    for i in range(10):
        g.record(True, -10.0)       # approved trades lose
        g.record(False, +10.0)      # vetoed trades would have won
    assert not g.enabled and "vetoed" in g.reason
    assert LiveGuard.from_state(g.state()).enabled is False


# ------------------------------------------------------------------ share sizing (config)
def test_static_pair_one_share_each():
    from spreadgrid.config import load_config
    from spreadgrid.strategy import StaticPairStrategy
    c = load_config(os.path.join(os.path.dirname(os.path.dirname(__file__)), "config/mu_qqq_static.toml"))
    assert c.static.ratio == "shares" and c.static.unit_shares == 1 and c.static.hedge_shares == 1
    d = StaticPairStrategy(c).on_bar({"MU": 640.0, "QQQ": 650.0, "IEF": 92.0})
    assert d.target_qty == 1 and d.hedge_qty_override == {"QQQ": -1}


def test_spread_grid_share_sizing():
    from spreadgrid.backtest import run_backtest
    c = cfg(spread={"mode": "momentum", "direction": "long_only", "entry_z": [1.0], "exit_z": 0.5,
                    "lookback": 30, "regime_rule": "none", "sizing": "shares", "unit_shares": 1,
                    "hedge_shares": 1, "beta_instability_cut": 0.0})
    r = run_backtest(c, synthetic(n=300, kappa=0.02))
    eng = r["engine"]
    assert r["stats"]["fills"] > 0
    assert all(abs(p.qty) <= 1 for p in eng.pf.positions.values())   # never more than 1 share per leg


# ------------------------------------------------------------------ durable state
def test_journal_trade_log_survives_reopen(tmp_path):
    p = str(tmp_path / "j.db")
    j = Journal(p)
    j.trade({"ticker": "MU", "closed": "2026-11-29T20:00:00", "pnl": 12.5})
    j.trade({"ticker": "AMD", "closed": "2026-11-29T21:00:00", "pnl": -3.0})
    j2 = Journal(p)
    t = j2.trades()
    assert [x["ticker"] for x in t] == ["MU", "AMD"] and t[0]["pnl"] == 12.5


PG = os.environ.get("SPREADGRID_TEST_PG")


@pytest.mark.skipif(not PG, reason="set SPREADGRID_TEST_PG=postgresql://... to run")
def test_postgres_mirror_restores_after_disk_wipe(tmp_path):
    from spreadgrid.persist import PgMirror
    ns = f"t{os.getpid()}"
    a = Journal(str(tmp_path / "a.db"))
    a.put("perp_state", {"pairs": {"MU": {"ticker": "MU", "status": "open", "q_t": 1, "q_h": -1}}})
    a.put("book", {"MU": [1, 640.0], "QQQ": [-1, 650.0]})
    a.trade({"ticker": "AMD", "closed": "2026-11-29T21:00:00", "pnl": 7.0})
    a.mark("2026-11-29T21:00:00", 100007.0, 1290.0, -10.0)
    m = PgMirror(PG, ns)
    m.push(a)
    # Render wipes the disk: a brand-new empty SQLite file
    b = Journal(str(tmp_path / "b.db"))
    PgMirror(PG, ns).restore(b)
    assert b.get("book") == {"MU": [1, 640.0], "QQQ": [-1, 650.0]}
    assert b.get("perp_state")["pairs"]["MU"]["status"] == "open"
    assert [x["ticker"] for x in b.trades()] == ["AMD"]
    assert b.db.execute("SELECT COUNT(*) FROM equity").fetchone()[0] == 1
    # incremental push: only new trades are sent
    a.trade({"ticker": "MU", "closed": "2026-11-30T21:00:00", "pnl": 1.0})
    m.push(a)
    c = Journal(str(tmp_path / "c.db"))
    PgMirror(PG, ns).restore(c)
    assert [x["ticker"] for x in c.trades()] == ["AMD", "MU"]
    with m.conn.cursor() as cur:
        for tname in ("sg_kv", "sg_trades", "sg_equity"):
            cur.execute(f"DELETE FROM {tname} WHERE ns=%s", (ns,))


# ------------------------------------------------------------------ perp engine
def perp_setup(tmp_path, tickers=("MU",), params=None, db="p.db"):
    from spreadgrid.perp_live import PerpLiveEngine, PerpParams
    df = synthetic(n=300, noise=0.01)
    df.index = pd.bdate_range("2025-01-01", periods=len(df))
    for i, t in enumerate(tickers[1:]):
        df[t] = df.MU * (1 + 0.01 * (i + 1))
    c = cfg(mode="paper", spread={"lookback": 60, "regime_rule": "none"})
    c.risk.max_symbol_notional, c.risk.max_order_notional, c.risk.max_gross_leverage = 10**6, 10**6, 10
    j = Journal(str(tmp_path / db))
    p = params or PerpParams(confirm_s=60, min_hold_s=0, trade_hours="always", funding=False)
    eng = PerpLiveEngine(c, list(tickers), df, PaperBroker(c.costs), j, set(tickers), p)
    return eng, df, j


def test_perp_default_sizing_is_one_share_each(tmp_path):
    eng, df, j = perp_setup(tmp_path)
    assert eng.p.sizing == "shares" and eng.p.unit_shares == 1 and eng.p.hedge_shares == 1
    t0 = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
    mu, q = float(df.MU.iloc[-1]) * 1.2, float(df.QQQ.iloc[-1])
    for s in range(0, 130, 10):
        eng.tick(t0 + timedelta(seconds=s), {"MU": mu, "QQQ": q})
    assert eng.pairs["MU"].status == "open"
    assert eng.pf.qtys() == {"MU": 1, "QQQ": -1}


def test_perp_max_open_cap(tmp_path):
    from spreadgrid.perp_live import PerpParams
    eng, df, j = perp_setup(tmp_path, ("MU", "AAA", "BBB"),
                            PerpParams(confirm_s=0, min_hold_s=0, trade_hours="always", funding=False, max_open=2))
    t0 = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
    px = {t: float(df[t].iloc[-1]) * 1.3 for t in ("MU", "AAA", "BBB")}
    px["QQQ"] = float(df.QQQ.iloc[-1])
    for s in range(0, 60, 10):
        eng.tick(t0 + timedelta(seconds=s), px)
    assert eng.n_open() == 2


def test_perp_funding_accrues_against_long(tmp_path):
    from spreadgrid.perp_live import PerpParams
    eng, df, j = perp_setup(tmp_path, params=PerpParams(confirm_s=0, min_hold_s=0, trade_hours="always", funding=True,
                                                        sizing="notional", unit=10_000))
    eng.funding_src = lambda: {"MU": 0.0001, "QQQ": 0.0}            # 1 bp / hour, longs pay
    t0 = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
    px = {"MU": float(df.MU.iloc[-1]) * 1.3, "QQQ": float(df.QQQ.iloc[-1])}
    eng.tick(t0, px)
    eng.tick(t0 + timedelta(seconds=1), px)
    assert eng.pairs["MU"].status == "open"
    eng.tick(t0 + timedelta(hours=10), px)
    notional = eng.pairs["MU"].q_t * px["MU"]
    assert eng.pairs["MU"].funding == pytest.approx(-notional * 0.0001 * 10, rel=0.01)


def test_perp_restart_restores_open_pair_and_trades(tmp_path):
    eng, df, j = perp_setup(tmp_path)
    t0 = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
    mu, q = float(df.MU.iloc[-1]) * 1.2, float(df.QQQ.iloc[-1])
    for s in range(0, 130, 10):
        eng.tick(t0 + timedelta(seconds=s), {"MU": mu, "QQQ": q})
    eng._save(force=True)
    eng2, _, _ = perp_setup(tmp_path)                                # same journal file
    assert eng2.pairs["MU"].status == "open" and eng2.pf.qtys() == {"MU": 1, "QQQ": -1}


def test_perp_gate_vectorised_is_fast():
    import time
    from spreadgrid.perp_gate import compute_gate
    df = daily(1500)
    for k in range(20):
        df[f"T{k}"] = df.MU * np.exp(np.random.default_rng(k).normal(0, 0.01, len(df)).cumsum())
    t = time.time()
    g = compute_gate(df, [f"T{k}" for k in range(20)] + ["MU"], asof=df.index[-1] + pd.Timedelta(days=1))
    assert time.time() - t < 10 and set(g["allowed"]) <= set(g["tickers"])


def test_universe_filters_non_equities():
    from spreadgrid.universe import candidates
    mk = {"xyz": ["xyz:XYZ100", "xyz:MU", "xyz:GOLD", "xyz:SOXL", "xyz:SKHX", "xyz:EUR", "xyz:OAI"],
          "para": ["para:MU", "para:STX"]}
    c = candidates(mk)
    assert set(c) == {"MU", "SKHX", "STX"}
    assert c["MU"]["coin"] == "xyz:MU" and c["SKHX"]["yahoo"] == "000660.KS"


# ---------------------------------------------------------------- two-sided user spec
def _perp_engine(tmp_path, **kw):
    from test_engine import cfg, synthetic
    from spreadgrid.perp_live import PerpLiveEngine, PerpParams
    df = synthetic(n=400, noise=0.01)
    df.index = pd.bdate_range("2024-06-03", periods=len(df))
    c = cfg(mode="paper", spread={"lookback": 60, "regime_rule": "none"})
    c.risk.max_symbol_notional, c.risk.max_order_notional, c.risk.max_gross_leverage = 10**6, 10**6, 10
    p = PerpParams(confirm_s=60, min_hold_s=0, trade_hours="always", **kw)
    eng = PerpLiveEngine(c, ["MU"], df, PaperBroker(c.costs, fill_on_submit=True), Journal(str(tmp_path / "e.db")), {"MU"}, p)
    return eng, float(df.MU.iloc[-1]), float(df.QQQ.iloc[-1])


def _run(eng, seq, t0=datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)):
    st = []
    for s, mu, q in seq:
        eng.tick(t0 + timedelta(seconds=s), {"MU": mu, "QQQ": q})
        st.append((eng.pairs["MU"].status, eng.pairs["MU"].side))
    return st


def test_two_sided_default_shorts_stock_when_z_below_minus_one(tmp_path):
    eng, mu, q = _perp_engine(tmp_path)
    assert eng.p.side == "both" and eng.p.sizing == "shares"
    st = _run(eng, [(i, mu * 0.85, q) for i in range(0, 130, 10)])           # MU lags -> z <= -1
    assert ("open", -1) in st
    assert eng.pf.qty("MU") == -1 and eng.pf.qty("QQQ") == 1                 # 1 share : 1 share, reversed
    st = _run(eng, [(200 + i, mu * 1.0, q) for i in range(0, 130, 10)])       # back to normal -> exit
    assert eng.trades and eng.trades[-1]["q_t"] == -1 and "short stock" in eng.trades[-1]["side"]
    assert eng.pf.qty("MU") == 0


def test_sign_flip_closes_then_reenters_other_way(tmp_path):
    eng, mu, q = _perp_engine(tmp_path)
    _run(eng, [(i, mu * 1.15, q) for i in range(0, 130, 10)])
    assert eng.pairs["MU"].side == 1 and eng.pairs["MU"].status == "open"
    st = _run(eng, [(300 + i, mu * 0.85, q) for i in range(0, 300, 10)])     # straight to z <= -1
    assert eng.trades[-1]["why"] == "z flipped sign"
    assert st[-1] == ("open", -1)


def test_one_sided_option_never_shorts_stock(tmp_path):
    eng, mu, q = _perp_engine(tmp_path, side="long")
    st = _run(eng, [(i, mu * 0.85, q) for i in range(0, 130, 10)])
    assert all(s[0] == "flat" for s in st)


def test_trend_filter_blocks_long_stock_in_qqq_downtrend(tmp_path):
    eng, mu, q = _perp_engine(tmp_path, trend_filter=True, trend_ma=50)
    eng.hedge_ma = q * 1.2                                                   # QQQ below its MA -> downtrend
    st = _run(eng, [(i, mu * 1.15, q) for i in range(0, 130, 10)])
    assert all(s[0] == "flat" for s in st)
    eng.hedge_ma = q * 0.8                                                   # uptrend -> long allowed
    st = _run(eng, [(200 + i, mu * 1.15, q) for i in range(0, 130, 10)])
    assert ("open", 1) in st


def test_beta_sizing_resizes_hedge_only_beyond_band(tmp_path):
    eng, mu, q = _perp_engine(tmp_path, sizing="beta", unit=10_000)
    _run(eng, [(i, mu * 1.15, q) for i in range(0, 130, 10)])
    pr = eng.pairs["MU"]
    qh0 = pr.q_h
    sn = eng.snaps["MU"]
    assert qh0 == -int(round(abs(sn["beta"]) * 10_000 / q))
    sn["beta"] = pr.beta_open * 1.05                                          # inside the 10% band: no resize
    _run(eng, [(200, mu * 1.15, q)])
    assert eng.pairs["MU"].q_h == qh0
    sn["beta"] = pr.beta_open * 1.5                                           # beyond: resize
    _run(eng, [(210, mu * 1.15, q)])
    assert eng.pairs["MU"].q_h != qh0 and eng.pf.qty("QQQ") == eng.pairs["MU"].q_h


def test_vector_trend_filter_both_sides_and_nan_safe_mask():
    idx = pd.bdate_range("2015-01-01", periods=600)
    q = pd.Series(np.linspace(100, 200, 600), index=idx)
    q.iloc[::7] = np.nan                                                     # holiday rows in a shared panel
    m = V.trend_mask(q, 200)
    assert m.iloc[250:].all() and not m.iloc[:150].any()
    df = daily(900)
    sig = V.rolling_spread(df.MU, df.QQQ, 252)
    up = pd.Series(True, index=sig.index)
    r = V.Rules(mode="momentum", side="both", entry_z=1.0, exit_z=0.5, regime_ma=200, regime_side="both")
    d = V.simulate(sig, r, V.Sizing("shares", 1, 1), V.Costs.perps(), regime=up)["signal"]
    assert (d >= 0).all()                                                    # uptrend: never short stock
    d = V.simulate(sig, r, V.Sizing("shares", 1, 1), V.Costs.perps(), regime=~up)["signal"]
    assert (d <= 0).all()


def test_live_rules_default_is_two_sided_spec():
    from spreadgrid.perp_run import load_live_params
    lr = json.load(open(os.path.join(ROOT, "config/live_rules.json")))
    assert lr["rules"]["side"] == "both" and lr["rules"]["entry_z"] == 1.0 and lr["rules"]["exit_z"] == 0.5
    p = load_live_params()
    assert p.side == "both" and p.entry_z == 1.0 and p.exit_z == 0.5 and p.sizing == "shares"
    assert load_live_params(os.path.join(ROOT, "config/momentum_long_rules.json")).side == "long"
