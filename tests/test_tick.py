"""Tick bars, O(1) incremental signals (must equal the vectorised research code), the tick book
(must reproduce beta_capture._sim trade for trade), unsigned order templates, the async paper
order path, the batched journal and the dashboard API."""
import asyncio
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from spreadgrid.beta_capture import BCParams, Prepared, capture_betas, residual_z, run, trend_state
from spreadgrid.tick_live import CLOCK_COIN, OrderTemplates, TickBook, TickEngine, sign_and_send
from spreadgrid.tickbars import BarTrend, IncrementalBetas, bars_from_candles, bars_from_trades
from spreadgrid.vector import Costs


def panel(n=900, m=6, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-11-01", periods=n, freq="2min", tz="UTC")
    rq = rng.normal(0, 0.001, n) + 0.0004 * np.sin(np.arange(n) / 60)
    q = pd.Series(600 * np.exp(np.cumsum(rq)), index=idx, name="QQQ")
    betas = np.linspace(0.6, 2.5, m)
    R = rq[:, None] * betas + rng.normal(0, 0.0015, (n, m))
    S = pd.DataFrame(np.exp(np.cumsum(R, 0)) * np.linspace(300, 900, m), index=idx, columns=[f"S{i}" for i in range(m)])
    S.iloc[:40, 0] = np.nan                                     # a late listing
    bond = pd.Series(90 * np.exp(np.cumsum(-0.5 * rq + rng.normal(0, 0.0005, n))), index=idx)
    return S, q, bond


def test_bars_from_candles_on_clock_count():
    idx = pd.date_range("2026-11-01", periods=6, freq="1min", tz="UTC")
    df = pd.DataFrame({"QQQ": [1, 2, 3, 4, 5, 6.0], "QQQ__n": [40, 40, 40, 250, 10, 90],
                       "MU": [10, np.nan, 12, 13, 14, 15.0], "MU__n": [3, 0, 2, 5, 0, 1]}, index=idx)
    b, nc = bars_from_candles(df, 100, with_counts=True)
    assert list(b["QQQ"]) == [3, 4, 6]         # cum 120 -> bar, 370 -> one bar (crosses 2), 380 -> none, 470 -> bar
    assert list(b["_trades"]) == [120, 250, 100]
    assert list(nc["MU"]) == [2, 5, 1]


def test_bars_from_trades_exact():
    rows = [(i * 1000, "xyz:XYZ100", 100 + i) for i in range(250)] + [(i * 1000 + 500, "xyz:MU", 50 + i) for i in range(250)]
    tr = pd.DataFrame(rows, columns=["time_ms", "coin", "px"])
    b = bars_from_trades(tr, 100, "xyz:XYZ100", {"xyz:XYZ100": "QQQ", "xyz:MU": "MU"})
    assert len(b) == 2 and list(b["QQQ"]) == [199, 299]
    assert list(b["MU"]) == [148, 248]                          # last MU print before the 100th clock trade


def test_incremental_betas_equal_pandas():
    S, q, _ = panel()
    cb = capture_betas(S, q, 120)
    z = residual_z(S, q, cb["beta"], 20)
    ib = IncrementalBetas(S.shape[1], 120, 20)
    outs = [ib.update(S.iloc[i].to_numpy(float), float(q.iloc[i])) for i in range(len(S))]
    for k, ref in (("beta", cb["beta"]), ("beta_up", cb["beta_up"]), ("beta_dn", cb["beta_dn"]), ("corr", cb["corr"]), ("z", z)):
        r = ref.iloc[-1].to_numpy()
        assert np.allclose(outs[-1][k], r, equal_nan=True, atol=1e-9), k


def test_bar_trend_equals_vectorised():
    _, q, _ = panel()
    bt = BarTrend(5, 21, 0.001, 2)
    st = [bt.update(x) for x in q]
    assert (np.array(st) == trend_state(q, 5, 21, 0.001, 2).to_numpy()).all()


@pytest.mark.parametrize("bond_filter,reverse,stop", [(False, True, 0.0), (True, True, 0.01), (False, False, 0.0)])
def test_tick_book_reproduces_simulator(bond_filter, reverse, stop):
    S, q, bond = panel()
    p = BCParams(fast=5, slow=34, thr=0.0005, confirm=2, top_k=2, beta_win=120, z_win=20, stop=stop,
                 bond_filter=bond_filter, reverse=reverse, sizing="shares", unit_shares=1, min_dollar_beta=0.5)
    C, bpy = Costs.perps(), 50_000
    r = run(Prepared(S, q, bond, 120, 20), p, C, bpy)
    bk = TickBook(100, p, list(S.columns), C, fund_per_bar=(C.funding_long_annual / bpy, C.funding_short_annual / bpy))
    P, Q, B = S.to_numpy(float), q.to_numpy(float), bond.to_numpy(float)
    for i in range(len(S) - 1):
        bk.on_bar(P[i], Q[i], B[i], float(i))
    tr = r.trades[r.trades["reason"] != "end"]
    assert len(tr) > 3
    assert bk.n_closed == len(tr)
    assert [c["ticker"] for c in bk.closed] == list(tr["ticker"])
    assert bk.realized == pytest.approx(tr["pnl"].sum(), abs=1e-6)


def test_order_templates_unsigned():
    tpl = OrderTemplates({"MU": "xyz:MU", "QQQ": "xyz:XYZ100"}, {"QQQ": 0.0243, "MU": 1.0},
                         {"xyz:MU": (110015, 3), "xyz:XYZ100": (110000, 4)})
    a = tpl.fill("QQQ", False, -1, 658.0)
    o = a["orders"][0]
    assert a["type"] == "order" and o["a"] == 110000 and o["b"] is False and o["s"] == "0.0243"
    assert o["t"] == {"limit": {"tif": "Ioc"}} and float(o["p"]) < 658.0 / 0.0243
    b = tpl.fill("MU", True, 1, 400.0)["orders"][0]
    assert b["s"] == "1.000" and float(b["p"]) > 400.0
    with pytest.raises(RuntimeError):
        sign_and_send(a)


def _engine(tmp_path, n_bars=300):
    S, q, bond = panel(n=n_bars + 400)
    names = list(S.columns)
    coin_of = {t: f"xyz:{t}" for t in names} | {"QQQ": CLOCK_COIN, "TLT": "xyz:TLT"}
    fac = {t: 1.0 for t in names} | {"QQQ": 1.0, "TLT": 1.0}
    p = BCParams(fast=3, slow=13, thr=0.0, confirm=1, top_k=2, beta_win=60, z_win=10, bond_filter=False,
                 reverse=True, sizing="shares", unit_shares=1, min_dollar_beta=0.3).to_dict()
    eng = TickEngine(names, coin_of, fac, {"10T": {"params": p}}, str(tmp_path / "tick.db"), "10T",
                     templates=OrderTemplates(coin_of, fac))
    warm = pd.concat([S, q.rename("QQQ"), bond.rename("TLT")], axis=1)
    eng.warm("10T", warm.iloc[:400])
    return eng, warm.iloc[400:], names


def test_engine_hot_path_orders_and_journal(tmp_path):
    eng, live, names = _engine(tmp_path)

    async def go():
        eng.orders = asyncio.Queue()
        w = asyncio.create_task(eng.order_worker())
        for _, row in live.iterrows():
            eng.on_trades([{"coin": f"xyz:{t}", "px": str(row[t]), "sz": "1", "side": "B", "time": 0, "tid": 0}
                           for t in names if row[t] == row[t]], 0)
            for _ in range(10):
                import time
                eng.on_trades([{"coin": CLOCK_COIN, "px": str(row["QQQ"]), "sz": "0.1", "side": "A", "time": 0, "tid": 0}],
                              time.perf_counter_ns())
                await asyncio.sleep(0)
        await asyncio.sleep(0.01)
        w.cancel()
    asyncio.run(go())
    bk = eng.books["10T"]
    assert bk.t + 1 == 400 + len(live)                         # one bar per 10 clock trades
    assert len(eng.paper_orders) > 0 and bk.n_closed > 0
    o = eng.paper_orders[-1]
    assert o["signed"] is False and len(o["hl_actions"]) == 2
    assert abs(o["stock_shares"]) == 1 and abs(o["qqq_shares"]) == 1
    lat = eng.lat.summary()
    assert lat["sent_us"]["p99"] < 50_000                      # < 50 ms in-process even on a slow CI box
    eng.journal.kv("perp_live", eng.snapshot())
    eng.journal.flush()
    from spreadgrid.dashboard.server import tick_snapshot
    snap = tick_snapshot(str(tmp_path / "tick.db"), str(tmp_path))
    assert snap["live"]["strategy"] == "tick_bc" and len(snap["trades"]) == bk.n_closed
    assert "10T" in snap["equity"]
    # dashboard clock switch request reaches the engine through the journal
    import sqlite3
    c = sqlite3.connect(tmp_path / "tick.db")
    c.execute("INSERT OR REPLACE INTO kv VALUES('clock_request', ?)", (json.dumps("10T"),))
    c.commit(); c.close()
    eng.journal.kv("x", 1)
    eng.journal.flush()
    assert eng.journal.requests.get("clock") == "10T"
    eng.journal.stop()


def test_edge_search_pair_simulator_accounting():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))
    from edge_search import _sim
    n = 6
    P = np.array([[100.0], [100], [102], [104], [104], [104]])
    Q = np.full(n, 600.0)
    E = np.zeros((n, 1)); E[1, 0] = 1                          # go long stock / short QQQ at bar 1
    XL = np.zeros((n, 1), bool); XL[3, 0] = True               # exit at bar 3
    pnl, T = _sim(P, Q, E, XL, XL.copy(), np.ones((n, 1)), 99, 0.0, 1, 10.0, 0.0, 0.0)
    assert len(T) == 1
    cost = (100 + 600) * 1e-3 + (104 + 600) * 1e-3
    assert T[0, 4] == pytest.approx(4.0 - cost)
    assert pnl.sum() == pytest.approx(4.0 - cost)
