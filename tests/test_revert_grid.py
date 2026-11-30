"""Mean-reversion (revert) pair grid: rules, fills, re-arm, range handling, live/backtest parity, config."""
import math
import os
import time

import numpy as np
import pytest

from spreadgrid import grid_config as gc
from spreadgrid.grid_live import GridBook, GridLive
from spreadgrid.revert_grid import RevertBook, RevertParams, leg_signs, run_revert
from spreadgrid.vector import Costs

class _NoCost:
    slippage_bps = fee_bps = maker_bps = funding_long_annual = funding_short_annual = 0.0


C0 = _NoCost()
C = Costs.perps()


def _run(p, q, costs=C0, **kw):
    pr = RevertParams(**{"step": 0.01, "max_levels": 4, **kw})
    return run_revert(np.array(p, float), np.array(q, float), pr, costs, 1000.0)


def test_leg_signs():
    assert leg_signs(0, +1) == (1.0, -1.0)      # qqq: buy-low = long ticker / short QQQ
    assert leg_signs(0, -1) == (-1.0, 1.0)
    assert leg_signs(1, +1) == (-1.0, 1.0)      # qqq_inv: buy-low = long QQQ / short ticker
    assert leg_signs(2, +1, 0.5) == (1.0, -0.5)  # spread with h = 0.5 QQQ shares


def test_buy_low_then_target_one_level_up_qqq_kind():
    # QQQ 600 -> 594 (level -1 at 594) -> 600 (target = level 0); ticker beta 2: 300 -> 294 -> 300
    q = [600, 598, 594, 597, 600, 601]
    p = [300, 298, 294, 297, 300, 301]
    pnl, T, *_ = _run(p, q, kind="qqq")
    assert len(T) == 1
    et, xt, dirn, tp, g0, k, why, _ = T[0]
    assert (et, xt, dirn, k, why) == (2, 4, 1, -1, 1)
    # long 1 ticker 294 -> 300 (+6), short 1 QQQ 594 -> 600 (-6) = 0 with no costs
    assert abs(tp) < 1e-9 and abs(pnl.sum()) < 1e-9


def test_sell_high_then_target_one_level_down_inverted_kind_maker_fill():
    q = [600, 602, 606.2, 603, 599.9, 599]
    p = [300, 302, 312, 306, 300, 299]
    pnl, T, *_ = _run(p, q, kind="qqq_inv", through_bp=1.0)
    assert len(T) == 1
    et, xt, dirn, tp, g0, k, why, _ = T[0]
    assert (dirn, k, why) == (-1, 1, 1)
    # qqq_inv sell-high: SHORT 1 QQQ at the level 606 (maker), LONG 1 ticker at 312; exit: QQQ bought at 600, ticker 300
    assert abs(tp - ((606 - 600) + (300 - 312))) < 1e-9


def test_spread_grid_round_trips_rearm_and_costs():
    # spread = p - q oscillates around -300 with amplitude > one step; step 1% of avg leg (450) = 4.5
    q = np.full(12, 600.0)
    sp = np.array([-300, -302, -305, -301, -299, -303, -305.5, -300, -295, -293, -298, -300.0])
    p = q + sp
    pnl, T, *_ = _run(p, q, kind="spread")
    rt = T[T[:, 6] == 1]
    assert len(rt) >= 3
    # two buy-low round trips at level -1 (the level re-arms after its take-profit)
    assert ((rt[:, 2] == 1) & (rt[:, 5] == -1)).sum() == 2
    assert (rt[:, 3] > 0).all()                           # no costs: every grid round trip earns >= one step
    pnl_c, T_c, *_ = run_revert(p, q, RevertParams(kind="spread", step=0.01, max_levels=4), C, 1000.0)
    assert pnl_c.sum() < pnl.sum()                         # costs are charged


def test_hold_keeps_stuck_inventory_and_range_stop_closes():
    q = 600 * (1 - 0.0025 * np.arange(60))                # steady 15% fall: buy-low levels fill and get stuck
    p = 300 * (1 - 0.005 * np.arange(60))
    _, T, nopen, gross, unrl = _run(p, q, kind="qqq", max_levels=4, range_stop=False)
    assert (T[:, 6] == 4).sum() == 4 and nopen.max() == 4   # K stuck pairs closed only at the window end
    assert unrl.min() < 0
    _, T2, *_ = _run(p, q, kind="qqq", max_levels=4, range_stop=True)
    assert (T2[:, 6] == 2).sum() >= 4                       # range stop realises them and re-anchors


def test_live_book_matches_backtest():
    rng = np.random.default_rng(3)
    n = 1500
    q = 600 * np.exp(np.cumsum(rng.normal(0, 0.003, n)))
    p = 150 * np.exp(np.cumsum(rng.normal(0, 0.002, n)) + 1.5 * np.log(q / 600))
    for kind in ("qqq", "qqq_inv", "spread"):
        for zone in ("anchored", "rolling"):
            for rs in (False, True):
                pr = RevertParams(kind=kind, zone=zone, step=0.005, max_levels=4, range_stop=rs)
                pnl, T, *_ = run_revert(p, q, pr, C, 1000.0)
                b = RevertBook("X", "t", step=0.005, max_levels=4, kind=kind, zone=zone, range_stop=rs, costs=C)
                for i in range(n):
                    b.on_bar(p[i], q[i], p[i - 1] if i else math.nan, q[i - 1] if i else math.nan, 1 / 1000.0, str(i))
                sim_real = T[T[:, 6] != 4, 3].sum()
                assert abs(b.realized - sim_real) < 1e-6, (kind, zone, rs)


def test_config_mode_fields_validate():
    ok, e = gc.validate("MU", "rule_60m", {"mode": "revert", "kind": "spread", "zone": "rolling", "range_stop": True})
    assert not e and ok["mode"] == "revert" and ok["range_stop"] is True
    for upd, word in (({"mode": "martingale"}, "mode"), ({"kind": "x"}, "kind"), ({"zone": "x"}, "zone"),
                      ({"range_stop": "yes"}, "range_stop")):
        _, e = gc.validate("MU", "rule_60m", upd)
        assert e and any(word in x for x in e)


def test_engine_builds_revert_book_per_pair_and_switches_when_flat(tmp_path, monkeypatch):
    p = tmp_path / "grid_pairs.json"
    monkeypatch.setattr(gc, "PATH", p)
    cfg = gc.fresh()
    cfg["pairs"]["MU"]["rule_fast"].update(mode="revert", kind="qqq", zone="anchored")
    gc.save(cfg, p)
    g = GridLive(str(tmp_path / "j.db"), ["MU", "AMD"], {"QQQ": 1.0})
    kinds = {b.key: b.mode for b in g.books}
    assert kinds["MU|rule_fast"] == "revert" and kinds["MU|rule_60m"] == "trend" and kinds["AMD|rule_fast"] == "trend"
    # switch AMD|rule_fast to revert at runtime: applied once the trend book is flat (it is)
    cfg, e = gc.apply_update(gc.load(p), "AMD", "rule_fast", {"mode": "revert", "kind": "spread"})
    assert not e
    gc.save(cfg, p); os.utime(p, (time.time() + 5, time.time() + 5))
    g.reload_config("now"); g._switch_modes("now")
    b = next(x for x in g.books if x.key == "AMD|rule_fast")
    assert isinstance(b, RevertBook) and b.kind == "spread"
    # trend books still work unchanged
    assert isinstance(next(x for x in g.books if x.key == "AMD|rule_60m"), GridBook)
    # state round-trips through the journal and is not mixed up between modes
    st = b.state(); nb = RevertBook("AMD", "rule_fast", 0.005, 4); nb.restore(st)
    assert nb.kind == "spread"
    tb = GridBook("AMD", "rule_fast", 0.005, 4.0, 4, 0.0); tb.restore(st)
    assert tb.A is None


def test_tlt_reversed_direction():
    # bonds rise when QQQ falls. QQQ 600 -> 594 (buy-low level -1) -> 600 (target); TLT 90 -> 91 -> 90
    q = [600, 598, 594, 597, 600, 601]
    p = [90, 90.3, 91, 90.5, 90, 89.9]
    _, T, *_ = _run(p, q, kind="qqq", tsign=-1)
    assert len(T) == 1 and T[0, 2] == 1
    # reversed: where a stock pair is long the ticker, the TLT pair is SHORT TLT (and short 1 QQQ)
    # short TLT 91 -> 90 (+1), short QQQ 594 -> 600 (-6)
    assert abs(T[0, 3] - (1 - 6)) < 1e-9
    _, T2, *_ = _run(p, q, kind="qqq", tsign=1)                # as-is: long TLT / short QQQ
    assert abs(T2[0, 3] - (-1 - 6)) < 1e-9


def test_follow_dollar_target_hold_and_stacking():
    # QQQ falls through two 1% levels -> two beta-capture pairs (long ticker / short QQQ); no stop while it falls
    q = [600, 597, 593, 590, 585, 588, 594, 600]
    p = [300, 297, 291, 288, 280, 284, 294, 302]
    pnl, T, nopen, *_ = _run(p, q, kind="qqq", zone="follow", step=0.01, target=4.0, max_levels=8)
    assert nopen.max() >= 3                                   # entries re-centred every bar, pairs stack, held
    assert (T[:, 6] == 1).any() and (T[T[:, 6] == 1, 3] >= 4.0 - 1e-9).all()   # $ target on gross pair P&L
    assert (T[T[:, 0] <= 4, 2] == 1).all()                    # only buy-low pairs open on the way down
    assert (T[T[:, 0] >= 5, 2] == -1).all()                   # sell-high pairs open on the way back up


def test_follow_live_book_matches_backtest():
    rng = np.random.default_rng(5)
    n = 2000
    q = 600 * np.exp(np.cumsum(rng.normal(0, 0.003, n)))
    p = 200 * np.exp(np.cumsum(rng.normal(0, 0.002, n)) + 2.0 * np.log(q / 600))
    for kind in ("qqq", "spread"):
        pr = RevertParams(kind=kind, zone="follow", step=0.005, target=3.0, max_levels=6)
        pnl, T, *_ = run_revert(p, q, pr, C, 1000.0)
        b = RevertBook("X", "t", step=0.005, max_levels=6, kind=kind, zone="follow", target=3.0, costs=C)
        for i in range(n):
            b.on_bar(p[i], q[i], p[i - 1] if i else math.nan, q[i - 1] if i else math.nan, 1 / 1000.0, str(i))
        assert abs(b.realized - T[T[:, 6] == 1, 3].sum()) < 1e-6 and b.n_closed == int((T[:, 6] == 1).sum())


def test_follow_bond_filter_blocks_entries():
    q = [600, 597, 593, 590, 585, 588, 594, 600]
    p = [300, 297, 291, 288, 280, 284, 294, 302]
    pr = RevertParams(kind="qqq", zone="follow", step=0.01, target=4.0, max_levels=8)
    _, T, *_ = run_revert(np.array(p, float), np.array(q, float), pr, C0, 1000.0, allow=np.zeros(8, bool))
    assert len(T) == 0


def test_restart_archives_trend_books_and_reports_risk_and_bonds(tmp_path, monkeypatch):
    p = tmp_path / "grid_pairs.json"
    monkeypatch.setattr(gc, "PATH", p)
    gc.save(gc.fresh(), p)
    import itertools
    from spreadgrid import grid_live as gl
    cnt = itertools.count()
    monkeypatch.setattr(gl, "_now", lambda: f"2026-11-30T00:{next(cnt) // 60 % 60:02d}:{next(cnt) % 60:02d}+00:00")
    db = str(tmp_path / "j.db")
    g = GridLive(db, ["MU"], {"QQQ": 1.0})
    g.px["MU"], g.q, g.bond = 100.0, 600.0, 90.0
    for i in range(40):                                   # trend bars, then a snapshot with P&L
        g.q = 600.0 * (1 + 0.001 * math.sin(i)); g.bond = 90.0 * (1 - 0.001 * math.sin(i)); g._bar()
    g.j.db.close()
    cfg = gc.load(p)
    for ps in ("rule_60m", "rule_fast"):
        cfg, e = gc.apply_update(cfg, "MU", ps, {"mode": "revert", "zone": "follow", "kind": "qqq", "target": 8.0})
        assert not e
    gc.save(cfg, p)
    g2 = GridLive(db, ["MU"], {"QQQ": 1.0})                # restart: trend state archived, revert books fresh
    assert all(b.mode == "revert" for b in g2.books)
    a = g2.archived_summary()
    assert a["books"] == 2 and a["n_archives"] == 1
    br = g2.bond_readout()
    assert br["bars"] >= 31 and br["corr_60"] < -0.9 and br["bonds_opposite_qqq_now"] is True
    b = g2.books[0]
    b.on_bar(100, 600, math.nan, math.nan, 0, "t0")          # spacing drawn
    b.on_bar(99, 588, 100, 600, 0, "t1")                    # buy-low entry filled
    b.on_bar(90, 590, 99, 588, 0, "t2")                     # stock falls: open loss
    v = b.view(90, 590)
    assert v["open_pairs"] >= 1 and v["worst_open"] < 0 and v["max_dd_mtm"] < 0 and v["max_open"] >= 1
    snap = g2.snapshot()
    assert snap["modes"] == ["revert"] and "archived" in snap and "bond" in snap
