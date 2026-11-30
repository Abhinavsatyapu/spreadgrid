import os
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from spreadgrid.beta_capture import (BCParams, Prepared, capture_betas, dollar_beta, regime, run, stats,  # noqa: E402
                                     trend_state)
from spreadgrid.brokers.paper import PaperBroker  # noqa: E402
from spreadgrid.config import load_config  # noqa: E402
from spreadgrid.journal import Journal  # noqa: E402
from spreadgrid.vector import Costs  # noqa: E402

T0 = pd.Timestamp("2026-10-01 13:30", tz="UTC")


def path(rets, p0=100.0):
    return p0 * np.cumprod(1 + np.asarray(rets))


def market(n=600, seed=3):
    """QQQ with an up-leg, a down-leg, an up-leg; HI = high upside beta (3 up / 1.5 down);
    LO = beta 0.5; bond = mirror of QQQ (risk-on when QQQ rises)."""
    rng = np.random.default_rng(seed)
    drift = np.r_[np.full(n // 3, 0.002), np.full(n // 3, -0.002), np.full(n - 2 * (n // 3), 0.002)]
    q = drift + rng.normal(0, 0.001, n)
    hi = np.where(q > 0, 3.0 * q, 1.5 * q) + rng.normal(0, 0.0005, n)
    lo = 0.5 * q + rng.normal(0, 0.0005, n)
    bond = -0.5 * drift + rng.normal(0, 0.0003, n)
    idx = pd.date_range(T0, periods=n, freq="5min")
    return pd.DataFrame({"QQQ": path(q, 600), "HI": path(hi, 700), "LO": path(lo, 50), "TLT": path(bond, 90)}, index=idx)


def test_trend_state_hysteresis_and_confirmation():
    up = pd.Series(path(np.full(80, 0.002)))
    s = trend_state(up, 3, 10, 0.001, 3)
    assert s.iloc[-1] == 1 and s.iloc[:10].eq(0).all()
    first = int(np.argmax(s.to_numpy() == 1))
    raw = trend_state(up, 3, 10, 0.001, 1)
    assert first == int(np.argmax(raw.to_numpy() == 1)) + 2          # confirm=3 -> 2 bars later
    flat = pd.Series(100 + np.random.default_rng(0).normal(0, 0.001, 200))
    assert trend_state(flat, 3, 10, 0.002, 1).abs().sum() == 0         # noise floor: no calls


def test_capture_betas_up_down():
    m = market()
    b = capture_betas(m[["HI", "LO"]], m["QQQ"], 150)
    assert b["beta_up"]["HI"].iloc[-1] == pytest.approx(3.0, abs=0.3)
    assert b["beta_dn"]["HI"].iloc[-1] == pytest.approx(1.5, abs=0.3)
    assert b["beta"]["LO"].iloc[-1] == pytest.approx(0.5, abs=0.15)
    assert b["corr"]["HI"].iloc[-1] > 0.8


def test_regime_bond_filter_and_reverse():
    m = market()
    p = BCParams(fast=5, slow=20, thr=0.001, confirm=1)
    r = regime(m["QQQ"], m["TLT"], p)
    assert (r["side"].iloc[100:190] == 1).mean() > 0.9                 # QQQ up, bonds down
    assert (r["side"].iloc[300:390] == -1).mean() > 0.9                # QQQ down, bonds up: reverse side
    r2 = regime(m["QQQ"], m["TLT"], BCParams(fast=5, slow=20, thr=0.001, confirm=1, reverse=False))
    assert (r2["side"] < 0).sum() == 0
    bond_up = pd.Series(path(np.full(len(m), 0.001), 90), index=m.index)  # bonds rallying all along
    r3 = regime(m["QQQ"], bond_up, p)
    assert (r3["side"].iloc[100:190] == 1).sum() == 0                   # risk-on blocked by the bond filter


def test_sim_long_high_beta_profits_and_exits_on_flip():
    m = market()
    prep = Prepared(m[["HI", "LO"]], m["QQQ"], m["TLT"], 150, 20)
    p = BCParams(fast=5, slow=20, thr=0.001, confirm=1, top_k=1, beta_win=150, sizing="shares",
                 min_dollar_beta=1.0, min_corr=0.3)
    r = run(prep, p, Costs.perps(), 19656)
    tr = r.trades
    assert len(tr) >= 2 and set(tr["ticker"]) == {"HI"}
    longs, shorts = tr[tr["side"] > 0], tr[tr["side"] < 0]
    assert len(longs) and len(shorts)
    assert longs["pnl"].sum() > 0 and shorts["pnl"].sum() > 0
    assert (tr["reason"].isin(["regime", "end"])).all()
    assert (tr["qs"].abs() == 1).all() and (tr["qh"].abs() == 1).all()   # 1 share : 1 share
    assert (np.sign(tr["qs"]) == -np.sign(tr["qh"])).all()
    assert (tr.loc[tr["side"] > 0, "nq"] > 0).all()                       # net long the market in risk-on
    s = stats(r, 19656)
    assert s["short_trades"] >= 1 and s["funding_short_stock"] >= 0 and s["funding_long_stock"] <= 0


def test_share_sizing_skips_cheap_stocks_that_would_be_net_short():
    m = market()
    db = dollar_beta(m[["HI", "LO"]], m["QQQ"], capture_betas(m[["HI", "LO"]], m["QQQ"], 150)["beta"])
    assert db["LO"].iloc[-1] < 0.1 and db["HI"].iloc[-1] > 1.0
    prep = Prepared(m[["LO"]], m["QQQ"], m["TLT"], 150, 20)
    p = BCParams(fast=5, slow=20, thr=0.001, confirm=1, top_k=1, beta_win=150, sizing="shares", beta_lo=0.1)
    assert len(run(prep, p, Costs.perps(), 19656).trades) == 0
    p.sizing = "notional"
    assert len(run(prep, p, Costs.perps(), 19656).trades) > 0


def test_stop_exit_reason():
    m = market()
    prep = Prepared(m[["HI"]], m["QQQ"], m["TLT"], 150, 20)
    side = pd.Series((np.arange(len(m)) >= 200).astype(float), index=m.index)   # forced long in the down-leg
    p = BCParams(top_k=1, sizing="notional", stop=0.01, cool=1000, min_corr=0.0)
    r = run(prep, p, Costs.perps(), 19656, side_override=side)
    assert "stop" in set(r.trades["reason"])


def _engine(tmp_path, m, bc):
    from spreadgrid.beta_live import BetaCaptureEngine
    from spreadgrid.perp_live import PerpParams
    c = load_config(costs={"bars_per_year": 52}, risk={"max_drawdown_pct": 1.0, "max_daily_loss_pct": 0.99})
    c.risk.max_symbol_notional, c.risk.max_order_notional, c.risk.max_gross_leverage = 10**6, 10**6, 10
    c.risk.max_orders_per_min = 10**6
    daily = pd.DataFrame({k: [100.0] * 5 for k in ["QQQ", "HI", "LO"]}, index=pd.bdate_range("2026-09-01", periods=5))
    p = PerpParams(sizing=bc.sizing, max_open=bc.top_k, min_hold_s=0)
    eng = BetaCaptureEngine(c, ["HI", "LO"], daily, PaperBroker(c.costs, fill_on_submit=True),
                            Journal(str(tmp_path / "bc.db")), {"HI", "LO"}, p, bc=bc, bars=m, bar_seconds=300,
                            funding_src=lambda: {})
    return eng


def test_live_engine_regime_entries_flip_and_reverse(tmp_path):
    m = market()
    bc = BCParams(fast=5, slow=20, thr=0.001, confirm=1, top_k=1, beta_win=150, z_win=20, min_corr=0.3,
                  min_dollar_beta=1.0)
    warm = m.iloc[:150]                                                  # ends inside the up-leg
    eng = _engine(tmp_path, warm, bc)
    clock = {"ts": 0.0}
    eng.risk.clock = lambda: clock["ts"]
    seen = set()
    for ts, row in m.iloc[150:].iterrows():
        now = ts.to_pydatetime()
        clock["ts"] = now.timestamp()
        eng.tick(now, {k: float(v) for k, v in row.items()})
        for t, pr in eng.pairs.items():
            if pr.status == "open":
                seen.add((t, pr.side, pr.q_t, pr.q_h))
    assert ("HI", 1, 1, -1) in seen and ("HI", -1, -1, 1) in seen        # both sides, 1 share : 1 share
    assert all(t == "HI" for t, *_ in seen)                              # LO is too cheap for 1:1 shares
    whys = {t["why"].split(":")[0] for t in eng.trades}
    assert "regime flip" in whys
    lv = eng.live
    assert lv["strategy"] == "beta_capture" and lv["regime"]["label"] in ("RISK-ON", "RISK-OFF", "FLAT")
    assert "HI" in lv["board"] and lv["board"]["HI"]["beta_up"] > lv["board"]["HI"]["beta_dn"]
    assert sum(t["pnl"] for t in eng.trades) > 0
    assert all(t["features"] and "net_qqq_usd" in t["features"] for t in eng.trades)


def test_live_trend_time_confirmation():
    from spreadgrid.beta_live import LiveTrend
    lt = LiveTrend(3, 10, 0.001, confirm_s=600)
    lt.warm(np.full(30, 100.0), 0)
    assert lt.update(101.0, 0.0) == 0                                    # raw +1, not yet confirmed
    assert lt.update(101.0, 300.0) == 0
    assert lt.update(101.0, 600.0) == 1                                  # held 10 minutes -> published
    assert lt.update(100.0, 700.0) == 1                                  # back near the EMA: hysteresis


def test_load_bc_rules_and_cli_default():
    from spreadgrid.perp_run import load_bc_rules
    bc, bar_s, p = load_bc_rules()
    assert bc.bond_filter and bc.reverse and bar_s in (300, 3600)
    assert p.sizing in ("shares", "shares_scaled") and p.max_open == bc.top_k
    bc2, _, _ = load_bc_rules(reverse=False, bond_filter=False)
    assert not bc2.reverse and not bc2.bond_filter


def test_replay_journal_feeds_the_desk(tmp_path):
    from spreadgrid.dashboard.server import desk_snapshot
    from spreadgrid.replay import replay_beta_capture
    m = market(n=700)
    m = m.rename(columns={"HI": "MU", "LO": "AMD"})
    f = tmp_path / "bars.csv"
    m.to_csv(f)
    db = str(tmp_path / "r.db")
    eng = replay_beta_capture(db, start=str(m.index[160]), bars_file=str(f), tickers=["MU", "AMD"],
                              overrides=dict(fast=5, slow=20, thr=0.001, confirm=1, top_k=1, beta_win=150,
                                             z_win=20, min_corr=0.3, min_dollar_beta=0.5))
    assert len(eng.trades) >= 2
    snap = desk_snapshot(db, str(tmp_path))
    assert snap["live"]["strategy"] == "beta_capture" and "regime" in snap["live"]
    assert len(snap["trades"]) == len(eng.trades)
