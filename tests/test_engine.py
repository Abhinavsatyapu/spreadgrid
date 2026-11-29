import math
import os
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from spreadgrid.backtest import run_backtest
from spreadgrid.brokers.paper import PaperBroker
from spreadgrid.config import load_config
from spreadgrid.engine import Engine
from spreadgrid.journal import Journal
from spreadgrid.models import Fill, Order, OrderType, Position, Side
from spreadgrid.oms import OrderManager
from spreadgrid.portfolio import Portfolio
from spreadgrid.risk import RiskManager
from spreadgrid.signals import Regime, RegimeDetector, RollingSpread
from spreadgrid.strategy import LegGridStrategy, SpreadGridStrategy

T0 = datetime(2024, 1, 1)


def synthetic(n=400, beta=2.0, seed=1, kappa=0.3, noise=0.03):
    """Target = beta * QQQ (log) + mean-reverting OU residual."""
    rng = np.random.default_rng(seed)
    lq = np.cumsum(rng.normal(0.001, 0.02, n)) + math.log(400)
    e = np.zeros(n)
    for i in range(1, n):
        e[i] = e[i - 1] * (1 - kappa) + rng.normal(0, noise)
    lt = beta * (lq - lq[0]) + math.log(100) + e
    li = -0.2 * (lq - lq[0]) + math.log(95) + np.cumsum(rng.normal(0, 0.003, n))
    idx = pd.date_range("2015-01-02", periods=n, freq="W-FRI")
    return pd.DataFrame({"QQQ": np.exp(lq), "MU": np.exp(lt), "IEF": np.exp(li)}, index=idx)


def cfg(**kw):
    base = dict(costs={"bars_per_year": 52}, risk={"max_drawdown_pct": 1.0, "max_daily_loss_pct": 0.99})
    base.update(kw)
    return load_config(**base)


# ------------------------------------------------------------------ accounting
def test_position_flip_and_realized_pnl():
    p = Position("MU")
    p.apply(Fill("a", "MU", Side.BUY, 10, 100.0, T0))
    p.apply(Fill("b", "MU", Side.SELL, 15, 110.0, T0))     # close 10 (+100), open short 5 @110
    assert p.qty == -5 and p.avg_price == 110.0
    assert p.realized_pnl == pytest.approx(100.0)
    p.apply(Fill("c", "MU", Side.BUY, 5, 100.0, T0))
    assert p.qty == 0 and p.realized_pnl == pytest.approx(150.0)


# ------------------------------------------------------------------ signals
def test_spread_signal_is_causal():
    df = synthetic()
    a, b = RollingSpread(26), RollingSpread(26)
    za, zb = [], []
    df2 = df.copy()
    df2.iloc[300:] *= 3.0                      # change the future only
    for (_, r1), (_, r2) in zip(df.iterrows(), df2.iterrows()):
        za.append(a.update(r1.MU, [r1.QQQ]).z)
        zb.append(b.update(r2.MU, [r2.QQQ]).z)
    assert np.allclose(np.nan_to_num(za[:300]), np.nan_to_num(zb[:300]))


def test_spread_recovers_beta():
    df = synthetic(beta=2.0, noise=0.005)
    rs = RollingSpread(52)
    st = None
    for _, r in df.iterrows():
        st = rs.update(r.MU, [r.QQQ]) or st
    assert st.ready and abs(st.betas[0] - 2.0) < 0.15 and abs(st.hedge_betas[0] - 2.0) < 0.4


def test_regime_flight_to_quality():
    rd = RegimeDetector(ma=5, corr_window=5)
    st = None
    for i in range(20):                        # equity falls, bonds rally
        st = rd.update(100 - i, 90 + 0.2 * i)
    assert st.regime == Regime.RISK_OFF
    rd = RegimeDetector(ma=5, corr_window=5)
    for i in range(20):
        st = rd.update(100 + i, 90)
    assert st.regime == Regime.RISK_ON


# ------------------------------------------------------------------ strategy rules
def _drive(strat, zs):
    """Feed a strategy a spread with a prescribed z path by stubbing the model."""
    from spreadgrid.signals import SpreadState
    out = []
    for z in zs:
        strat.model.update = lambda t, h, z=z: SpreadState(True, (2.0,), (2.0,), 0, 0, z, 3.0, 0.8, 0.9)
        out.append(strat.on_bar({"MU": 100.0, "QQQ": 400.0, "IEF": 95.0}))
    return out


def test_mean_reversion_entry_exit_stop():
    c = cfg(spread={"regime_rule": "none"})
    s = SpreadGridStrategy(c)
    d = _drive(s, [0.5, -2.1, -2.6, -1.0, 0.1])
    assert [x.levels for x in d] == [0, 1, 2, 2, 0]           # long spread on negative z, exit at 0
    assert d[1].target_qty == 100 and d[1].hedge_ratios["QQQ"] == pytest.approx(-2.0)
    s = SpreadGridStrategy(c)
    d = _drive(s, [2.2, 3.1, 2.2, 2.2, 2.2, 2.2, 2.2])
    assert [x.levels for x in d] == [-1, 0, 0, 0, 0, -1, -1]  # stop, 4-bar cooldown, re-entry
    assert d[1].reason.startswith("STOP")


def test_momentum_mode_follows_strength():
    c = cfg(spread={"mode": "momentum", "entry_z": [1.0], "exit_z": 0.5, "regime_rule": "none"})
    s = SpreadGridStrategy(c)
    d = _drive(s, [0.2, 1.2, 0.8, 0.4, -1.3])
    assert [x.levels for x in d] == [0, 1, 1, 0, -1]


def test_leg_grid_inventory_rules():
    c = cfg(strategy="leg_grid", leg={"trend_ma": 2, "step_pct": 0.05, "unit_shares": 1, "max_levels": 4})
    s = LegGridStrategy(c)
    s.on_bar({"MU": 100, "QQQ": 100})
    d = s.on_bar({"MU": 100, "QQQ": 101})                       # uptrend -> anchor
    assert (d.target_qty, d.hedge_qty_override["QQQ"]) == (1, -1)
    d = s.on_bar({"MU": 94.9, "QQQ": 101.5})                     # MU -1 step -> buy more
    assert d.target_qty == 2
    d = s.on_bar({"MU": 106, "QQQ": 107})                        # MU +1 step -> sell, QQQ +1 step -> short more
    assert d.target_qty == 0 and d.hedge_qty_override["QQQ"] == -2


# ------------------------------------------------------------------ OMS / risk
def _oms(capital=100_000, partial=0.0, **risk):
    c = cfg(risk={"capital": capital, **risk})
    b = PaperBroker(c.costs, fill_on_submit=True, partial_fill_prob=partial)
    rm = RiskManager(c.risk, clock=lambda: 0.0)
    pf = Portfolio(capital, 0.0, 52)
    oms = OrderManager(b, rm, pf, Journal(None), c.execution, lambda s: True)
    return b, rm, pf, oms


def test_crossing_zero_splits_and_exits_bypass_halt():
    b, rm, pf, oms = _oms()
    px = {"MU": 100.0}
    b.update_market(px, T0)
    oms.rebalance({"MU": 50}, px, T0, None, True)
    assert pf.qty("MU") == 50
    rm.halt("test")
    oms.rebalance({"MU": -50}, px, T0, None, True)
    assert pf.qty("MU") == 0                    # reducing part allowed, opening short blocked
    assert any("halted" in r[3] for r in oms.rejects)


def test_fat_finger_and_gross_limits():
    b, rm, pf, oms = _oms(max_order_notional=5_000)
    px = {"MU": 100.0}
    b.update_market(px, T0)
    oms.rebalance({"MU": 100}, px, T0, None, True)       # $10k > $5k
    assert pf.qty("MU") == 0 and "max_order_notional" in oms.rejects[-1][3]


def test_kill_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    b, rm, pf, oms = _oms()
    open("KILL", "w").close()
    b.update_market({"MU": 100.0}, T0)
    oms.rebalance({"MU": 10}, {"MU": 100.0}, T0, None, True)
    assert pf.qty("MU") == 0


def test_legged_hedge_follows_actual_fill_with_partials():
    c = cfg(mode="paper", spread={"regime_rule": "none"})
    b = PaperBroker(c.costs, fill_on_submit=True, partial_fill_prob=1.0, seed=3)
    e = Engine(c, b, approval=lambda s: True, record=False)
    from spreadgrid.strategy import Decision
    e.last_decision = Decision(200, {"QQQ": -2.0}, "test", 1)
    e.desired = {"MU": 200, "QQQ": 0}
    ts = T0
    for i in range(40):                         # ticks: lead leg partials, hedge catches up
        ts += timedelta(seconds=30)
        e.on_tick(ts, {"MU": 100.0, "QQQ": 400.0})
        mu, q = e.pf.qty("MU"), e.pf.qty("QQQ")
        assert abs(q * 400) <= 2.0 * mu * 100 + 400 * 2   # never over-hedged
    assert e.pf.qty("MU") == 200 and e.pf.qty("QQQ") == -100


def test_drawdown_kill_switch_flattens():
    df = synthetic()
    df.loc[df.index[200]:, "MU"] *= 0.5        # crash the target
    c = cfg(risk={"max_drawdown_pct": 0.01}, spread={"regime_rule": "none", "max_half_life": 99})
    r = run_backtest(c, df)
    eng = r["engine"]
    assert eng.risk.halted and "drawdown" in eng.risk.halted
    assert eng.pf.qtys() == {}


# ------------------------------------------------------------------ end to end
def test_backtest_profits_on_mean_reverting_synthetic_and_is_market_neutral():
    df = synthetic(n=600, kappa=0.4, noise=0.03)
    c = cfg(spread={"regime_rule": "none", "max_half_life": 99}, fill_mode="same_close")
    s = run_backtest(c, df)["stats"]
    assert s["total_return"] > 0
    assert abs(s["beta_to_QQQ"]) < 0.1


def test_journal_restore(tmp_path):
    db = str(tmp_path / "j.db")
    c = cfg(mode="paper", db_path=db)
    b = PaperBroker(c.costs)
    e = Engine(c, b, journal=Journal(db), approval=lambda s: True, record=False)
    b.update_market({"MU": 100.0, "QQQ": 400.0}, T0)
    e.oms.rebalance({"MU": 30, "QQQ": -15}, {"MU": 100.0, "QQQ": 400.0}, T0, None, True)
    e.strategy.open_levels = {0}
    e.strategy.direction = 1
    e.save_book()
    b2 = PaperBroker(c.costs)
    e2 = Engine(c, b2, journal=Journal(db), approval=lambda s: True, record=False)
    e2.restore_book()
    assert e2.pf.qtys() == {"MU": 30, "QQQ": -15}
    assert e2.strategy.open_levels == {0} and e2.reconcile()


def test_config_validation():
    with pytest.raises(ValueError):
        load_config(spread={"entry_z": [2.0, 1.0]})
    with pytest.raises(ValueError):
        load_config(mode="live", broker="paper")
    with pytest.raises(ValueError):
        load_config(spread={"bogus": 1})


def test_live_loop_with_fake_feeds(tmp_path, monkeypatch):
    """Full live loop: warm-up from a history provider, quotes, bar close, journal."""
    import spreadgrid.live as live
    df = synthetic(n=200)

    class FakeHist:
        name = "fake"
        def history_many(self, syms, interval, bars):
            return df[[s for s in syms if s in df]]

    class FakeQuotes:
        def quotes(self, syms):
            return {s: (float(df[s].iloc[-1]), datetime.now(timezone.utc)) for s in syms}

    monkeypatch.setattr(live, "make_history", lambda *a, **k: FakeHist())
    monkeypatch.setattr(live, "make_quotes", lambda *a, **k: FakeQuotes())
    monkeypatch.setattr(live, "market_open", lambda now: True)
    monkeypatch.setattr(live, "bar_key", lambda now, iv: now.microsecond)   # new bar every loop
    monkeypatch.chdir(tmp_path)
    c = cfg(mode="paper", db_path=str(tmp_path / "s.db"), data={"poll_seconds": 0, "interval": "1wk"})
    live.run_live(c, max_loops=5)
    j = Journal(str(tmp_path / "s.db"))
    assert j.get("strategy_state") is not None


def test_exits_are_sliced_not_blocked_by_fat_finger_limit():
    b, rm, pf, oms = _oms(max_order_notional=5_000)
    px = {"MU": 100.0}
    b.update_market(px, T0)
    pf.positions["MU"] = Position("MU", 120, 100.0)
    b._pos["MU"] = 120
    rm.halt("test")
    oms.rebalance({"MU": 0}, px, T0, None, True)          # $12k exit, $5k max per order
    assert pf.qty("MU") == 0


def test_intraday_no_overnight_positions():
    rng = np.random.default_rng(0)
    days = pd.bdate_range("2026-09-01", periods=30)
    idx = [d + pd.Timedelta(hours=9, minutes=30) + pd.Timedelta(minutes=15 * i) for d in days for i in range(26)]
    n = len(idx)
    lq = np.cumsum(rng.normal(0, .002, n)) + np.log(600)
    e = np.zeros(n)
    for i in range(1, n):
        e[i] = e[i - 1] * .9 + rng.normal(0, .004)
    df = pd.DataFrame({"QQQ": np.exp(lq), "MU": np.exp(2 * (lq - lq[0]) + np.log(600) + e)}, index=idx)
    c = load_config(data={"interval": "15m"}, bond="", costs={"bars_per_year": 6552},
                    spread={"regime_rule": "none", "max_half_life": 99},
                    risk={"max_drawdown_pct": 1.0, "max_daily_loss_pct": 0.99})
    h = run_backtest(c, df)["history"]
    last = h.groupby(h.index.date).tail(1)
    assert (last.q_MU == 0).all() and (last.q_QQQ == 0).all()
    assert (h.reason == "EOD flatten").any()


def test_dashboard_snapshot_and_auth(tmp_path):
    import base64
    import threading
    import urllib.request
    from spreadgrid.dashboard import server
    db = str(tmp_path / "b.db")
    c = cfg(mode="paper", db_path=db, spread={"regime_rule": "none", "max_half_life": 99})
    run_backtest(c, synthetic(n=200), journal=Journal(db))
    snap = server.snapshot(db, str(tmp_path))
    assert snap["meta"]["target"] == "MU" and len(snap["signals"]) > 50 and snap["equity"]
    server.Handler.password, server.Handler.user = "pw", "me"
    srv = server.serve([db], 0, str(tmp_path), "127.0.0.1")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/api/books"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with pytest.raises(urllib.error.HTTPError):
        opener.open(url)
    req = urllib.request.Request(url, headers={"Authorization": "Basic " + base64.b64encode(b"me:pw").decode()})
    assert opener.open(req).read() == b'["b.db"]'
    srv.shutdown()
    server.Handler.password = ""


def test_static_pair_one_to_one():
    from spreadgrid.strategy import StaticPairStrategy
    c = cfg(strategy="pair_static", static={"unit_notional": 10_000, "filter": "always"})
    s = StaticPairStrategy(c)
    d = s.on_bar({"MU": 500.0, "QQQ": 400.0, "IEF": 95.0})
    assert d.target_qty == 20 and d.hedge_qty_override["QQQ"] == -25          # equal dollars
    c2 = cfg(strategy="pair_static", static={"ratio": "shares", "filter": "trend_flip", "trend_ma": 2})
    s2 = StaticPairStrategy(c2)
    s2.on_bar({"MU": 500.0, "QQQ": 400.0})
    d = s2.on_bar({"MU": 500.0, "QQQ": 390.0})                                  # QQQ below MA -> reversed
    assert d.target_qty == -20 and d.hedge_qty_override["QQQ"] == 20


def test_zscore_one_to_one_long_only():
    c = cfg(spread={"mode": "momentum", "entry_z": [1.0], "exit_z": 0.5, "regime_rule": "none",
                    "leg_ratio": "one_to_one", "direction": "long_only"})
    s = SpreadGridStrategy(c)
    d = _drive(s, [1.2, 0.8, 0.3, -1.4])
    assert [x.levels for x in d] == [1, 1, 0, 0]          # never takes the short-MU side
    assert d[0].hedge_ratios["QQQ"] == pytest.approx(-1.0)  # equal dollars on both legs


def test_multi_engine_nets_hedge_and_live_loop(tmp_path, monkeypatch):
    from spreadgrid.multi import MultiEngine
    from spreadgrid import live_multi
    df = synthetic(n=300)
    df["AMD"] = df["MU"] * np.exp(np.random.default_rng(5).normal(0, .01, len(df)).cumsum())
    c = cfg(spread={"mode": "momentum", "lookback": 26, "entry_z": [0.5], "exit_z": 0.0, "regime_rule": "none",
                    "leg_ratio": "one_to_one", "direction": "long_only"})
    c.mode = "backtest"
    eng = MultiEngine(c, ["MU", "AMD"], PaperBroker(c.costs), record=True)
    for ts, row in df.iterrows():
        eng.on_bar(ts.to_pydatetime(), row.to_dict())
        q = eng.pf.qtys()
        legs = sum(q.get(t, 0) * row[t] for t in ("MU", "AMD"))
        assert abs(legs + q.get("QQQ", 0) * row["QQQ"]) <= row["QQQ"] * 2 + 1e-6 or not legs   # one netted QQQ leg
    assert max(h["pairs_open"] for h in eng.history) >= 1

    class Hist:
        name = "fake"
        def history_many(self, syms, iv, bars):
            return df[[s for s in syms if s in df]]

    class Stream:
        name = "fake_ws"
        def quotes(self, syms):
            return {s: (float(df[s].iloc[-1]), datetime.now(timezone.utc)) for s in syms if s in df}
        def close(self):
            pass

    monkeypatch.chdir(tmp_path)
    c2 = cfg(mode="paper", db_path=str(tmp_path / "m.db"),
             spread={"mode": "momentum", "lookback": 26, "entry_z": [0.5], "exit_z": 0.0, "regime_rule": "none",
                     "leg_ratio": "one_to_one", "direction": "long_only"})
    monkeypatch.setattr(live_multi, "market_open", lambda now: True)
    monkeypatch.setattr(live_multi, "DECIDE_AT", datetime.min.time())
    e2 = live_multi.run_multi(c2, ["MU", "AMD"], poll=0, max_loops=3, history=Hist(), stream=Stream())
    live = Journal(str(tmp_path / "m.db")).get("live")
    assert set(live["z"]) == {"MU", "AMD"} and Journal(str(tmp_path / "m.db")).get("gate") is not None


def test_finnhub_stream_parses_trades(monkeypatch):
    from spreadgrid.feeds.stream import FinnhubStream
    import threading
    fs = object.__new__(FinnhubStream)
    fs._last, fs._lock, fs.msgs = {}, threading.Lock(), 0
    fs._on_message(None, '{"type":"trade","data":[{"s":"MU","p":650.1,"t":1764350000000,"v":10},'
                         '{"s":"MU","p":649.0,"t":1764349999000,"v":5}]}')
    fs._on_message(None, '{"type":"ping"}')
    px, ts = fs.quotes(["MU", "QQQ"])["MU"]
    assert px == 650.1 and "QQQ" not in fs.quotes(["QQQ"])          # older print does not overwrite newer


def test_perp_live_engine_entry_exit_and_trade_pnl(tmp_path):
    from spreadgrid.perp_live import PerpLiveEngine, PerpParams
    df = synthetic(n=300, noise=0.01)
    df.index = pd.bdate_range("2025-01-01", periods=len(df))
    c = cfg(mode="paper", spread={"lookback": 60, "regime_rule": "none"})
    c.risk.max_symbol_notional, c.risk.max_order_notional, c.risk.max_gross_leverage = 10**6, 10**6, 10
    j = Journal(str(tmp_path / "p.db"))
    eng = PerpLiveEngine(c, ["MU"], df, PaperBroker(c.costs), j, {"MU"},
                         PerpParams(confirm_s=60, min_hold_s=0, trade_hours="always", side="long"))
    base_mu, base_q = float(df.MU.iloc[-1]), float(df.QQQ.iloc[-1])
    t0 = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
    seq = [(i, base_mu * 1.15, base_q) for i in range(0, 130, 10)]          # MU jumps -> z high -> entry
    seq += [(200 + i, base_mu * 1.25, base_q) for i in range(0, 50, 10)]    # runs further -> profit
    seq += [(300 + i, base_mu * 0.97, base_q) for i in range(0, 130, 10)]   # falls back -> exit
    statuses = []
    for s, mu, q in seq:
        eng.tick(t0 + timedelta(seconds=s), {"MU": mu, "QQQ": q})
        statuses.append(eng.pairs["MU"].status)
    assert "entry_pending" in statuses and "open" in statuses and statuses[-1] == "flat"
    assert len(eng.trades) == 1
    tr = eng.trades[0]
    assert tr["q_t"] > 0 and tr["q_h"] < 0 and tr["exit_t"] < tr["entry_t"] * 1.0001
    assert j.get("perp_live")["trades"][0]["ticker"] == "MU"
    assert eng.pf.qtys() == {}                                               # book flat after exit


def test_fast_z_matches_peek():
    from spreadgrid.signals import fast_snapshot, fast_z, peek_spread
    df = synthetic(n=400)
    m = RollingSpread(60, 1)
    for _, r in df.iterrows():
        m.update(r.MU, [r.QQQ])
    sn = fast_snapshot(m)
    for k in (0.9, 1.0, 1.2):
        a = peek_spread(m, df.MU.iloc[-1] * k, [df.QQQ.iloc[-1]])
        assert fast_z(sn, df.MU.iloc[-1] * k, [df.QQQ.iloc[-1]]) == pytest.approx(a.z, rel=1e-9)
        assert sn["beta"] == pytest.approx(a.hedge_betas[0], rel=1e-9)
