import numpy as np

from spreadgrid.anchored_grid import EngineParams, GridParams, levels, run_engine, run_grid
from spreadgrid.beta_board import BetaBoard
from spreadgrid.vector import Costs

COSTS = Costs.perps()


def _path(qs, ps):
    return np.array(ps, float)[:, None], np.array(qs, float)


def test_trend_grid_pair_accounting_equal_moves_costs_only():
    # QQQ 600 -> 606 (crosses +1% level), ticker 300 -> 306: same $ move, spread 0, only costs remain
    P, Q = _path([600, 606, 606], [300, 306, 306])
    sel = np.zeros(3, np.int64)
    p = GridParams(step=0.01, target=100.0, max_levels=4, fill="taker", mode="trend")
    pnl, T = run_grid(P, Q, sel, sel, p, COSTS, 1e9)
    assert len(T) == 1 and T[0, 3] == 1            # one risk-on pair: long ticker / short QQQ
    c = (COSTS.fee_bps + COSTS.slippage_bps) * 1e-4
    assert abs(pnl.sum() - (-(306 + 606) * c * 2)) < 1e-6


def test_trend_grid_target_hit_long_pair():
    # ticker gains $10 more than QQQ after entry -> target $5 hit, exit reason 1
    P, Q = _path([600, 606, 607, 607], [300, 306, 317, 317])
    sel = np.zeros(4, np.int64)
    p = GridParams(step=0.01, target=5.0, max_levels=4, fill="taker")
    pnl, T = run_grid(P, Q, sel, sel, p, COSTS, 1e9)
    assert T[0, 7] == 1 and T[0, 4] > 5 - 3


def test_revert_mode_shorts_ticker_on_up_cross():
    P, Q = _path([600, 606, 606], [300, 306, 306])
    sel = np.zeros(3, np.int64)
    pnl, T = run_grid(P, Q, sel, sel, GridParams(step=0.01, target=100, mode="revert", fill="taker"), COSTS, 1e9)
    assert T[0, 3] == -1


def test_maker_needs_trade_through():
    P, Q = _path([600, 606.01, 606.01], [300, 306, 306])
    sel = np.zeros(3, np.int64)
    _, T = run_grid(P, Q, sel, sel, GridParams(step=0.01, target=100, fill="maker", through_bp=5), COSTS, 1e9)
    assert len(T) == 0                              # closed only 0.2bp through the 606 level
    _, T = run_grid(P, Q, sel, sel, GridParams(step=0.01, target=100, fill="maker", through_bp=0.1), COSTS, 1e9)
    assert len(T) == 1


def test_levels_and_engine_filters():
    lv = levels(600, GridParams(step=0.01, max_levels=2))
    assert [round(x["px"], 2) for x in lv] == [588.0, 594.0, 600.0, 606.0, 612.0]
    P, Q = _path([600, 606, 612, 612], [300, 306, 312, 312])
    n = 4
    sel = np.zeros(n, np.int64); yes = np.ones(n, bool); no = np.zeros(n, bool)
    atr = np.full(n, 6.0)
    p = EngineParams(step_pct=0.01, target_x=100, max_levels=4, maker=False)
    _, T = run_engine(P, Q, sel, sel, yes, yes, no, no, atr, p, COSTS, 1e9)
    assert len(T) == 2                                       # +1 and +2 levels
    _, T = run_engine(P, Q, sel, sel, no, yes, no, no, atr, p, COSTS, 1e9)
    assert len(T) == 0                                       # risk-on entries blocked by the regime mask
    pf = EngineParams(step_pct=0.01, target_x=100, max_levels=4, maker=False, flip_exit=True)
    flip = np.array([0, 0, 1, 0], bool)
    _, T = run_engine(P, Q, sel, sel, yes, yes, flip, no, atr, pf, COSTS, 1e9)
    assert 6 in T[:, 7]                                      # regime-flip exit
    pt = EngineParams(atr_k=1.0, target_x=100, max_levels=4, maker=False, time_stop=1)
    _, T = run_engine(P, Q, sel, sel, yes, yes, no, no, atr, pt, COSTS, 1e9)
    assert 5 in T[:, 7]                                      # ATR step of $6 and a 1-bar time-stop


def test_beta_board_dollar_beta_and_capture():
    bb = BetaBoard(["A", "B"], win=20)
    out = {"beta": np.array([2.0, 1.0]), "beta_up": np.array([2.0, 1.5]), "beta_dn": np.array([2.5, 0.5]),
           "corr": np.array([0.8, 0.9]), "z": np.zeros(2)}
    for _ in range(5):
        bb.update(out)
    b = bb.board(np.array([300.0, 900.0]), 600.0)
    r = {x["ticker"]: x for x in b["rows"]}
    assert abs(r["A"]["dollar_beta"] - 1.0) < 1e-12 and abs(r["B"]["dollar_beta"] - 1.5) < 1e-12
    assert abs(r["A"]["capture_long_per_1pct"] - 0.0) < 1e-12           # 2*300 - 600 = 0
    assert abs(r["B"]["capture_long_per_1pct"] - 7.5) < 1e-12           # 1.5*900 - 600 = 750 -> $7.5
    assert abs(r["A"]["capture_short_per_1pct"] - 1.5) < 1e-12          # 2.5*300 - 600 = 150 -> $1.5
    assert b["best_long"]["ticker"] == "B"


def test_live_gridbook_matches_backtest_sim():
    from spreadgrid.grid_live import GridBook
    rng = np.random.default_rng(3)
    n = 3000
    q = 600 * np.exp(np.cumsum(rng.normal(0, 0.003, n)))
    p = 300 * np.exp(np.cumsum(rng.normal(0, 0.006, n)) + 1.5 * np.log(q / 600))
    sel = np.zeros(n, np.int64)
    bpy = 20000.0
    gp = GridParams(step=0.005, target=4.0, max_levels=4, stop=8.0, fill="maker", through_bp=1.0)
    pnl, T = run_grid(p[:, None], q, sel, sel, gp, COSTS, bpy, window=(0, n - 1))
    b = GridBook("X", "t", 0.005, 4.0, 4, 8.0, through_bp=1.0, costs=COSTS)
    b.on_bar(p[0], q[0], np.nan, np.nan, 0, 0)          # anchors at the first close, like grid_sim
    closed = []
    for t in range(1, n - 1):
        closed += [e for e in b.on_bar(p[t], q[t], p[t - 1], q[t - 1], 1 / bpy, t) if "pnl" in e]
    # grid_sim force-closes at the window end; compare everything closed before the last bar
    sim_closed = T[T[:, 1] < n - 1]
    assert len(closed) == len(sim_closed)
    assert abs(sum(e["pnl"] for e in closed) - sim_closed[:, 4].sum()) < 1e-6
