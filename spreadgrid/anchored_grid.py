"""Anchored pair grid (the original SpreadGrid idea): 1 share ticker vs 1 share QQQ per grid level.

A grid of QQQ price levels is anchored at a price A (default: the price when the grid starts).
Level k is A*(1+k*step) for a percent step or A+k*step for a dollar step, for k = +-1 .. +-max_levels.

mode="trend" (the user's rule)
    QQQ crosses UP through level +k   -> open a risk-on pair:  buy 1 ticker, sell 1 QQQ
    QQQ crosses DOWN through level -k -> open a risk-off pair: sell 1 ticker, buy 1 QQQ
mode="revert" (the classic buy-low / sell-high grid)
    the opposite pair at each level (fade the move away from the anchor)

Each level holds at most one pair. A level re-arms after its pair closes and QQQ crosses the level
again. A pair closes at its take-profit `target` (spread P&L = s*[(ticker move) - (QQQ move)] in $
per 1:1 pair, or as a % of the pair's gross notional) or at an optional stop. The whole grid closes
and re-anchors at the current price when QQQ moves beyond max_levels+1 steps (stop/reset), or after
`reset_bars` bars.

Fill model on bar closes (no intrabar highs/lows available):
  * maker: in trend mode the QQQ leg is a resting limit at the level (sell above the market / buy
    below it). It fills at the level price only if a bar closes THROUGH the level by `through_bp`
    (queue position); a fill is also missed at random with probability `miss_p`. The ticker leg
    is hedged with a taker order at the bar close. Maker fee on the QQQ leg, taker + slippage on the
    ticker leg. Filling at the level while the bar traded beyond it is the adverse selection a
    resting order suffers.
  * taker: both legs at the bar close, taker fee + slippage.
Exits are taker on both legs at the bar close. Funding: longs pay, shorts receive, per bar.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
from numba import njit


@dataclass
class GridParams:
    step: float = 0.005            # 0.005 = 0.5% (step_mode "pct") or dollars (step_mode "usd")
    step_mode: str = "pct"
    target: float = 2.0            # $ per pair (target_mode "usd") or fraction of gross (target_mode "pct")
    target_mode: str = "usd"
    max_levels: int = 4
    stop: float = 0.0              # same units as target, 0 = none
    reset_bars: int = 0            # re-anchor after N bars (0 = only on the max-levels breach)
    mode: str = "trend"            # trend | revert
    fill: str = "maker"            # maker | taker
    through_bp: float = 1.0
    miss_p: float = 0.0
    sides: int = 0                 # 0 both, 1 risk-on pairs only, -1 risk-off pairs only
    select: str = "top"            # top (best beta name) | <TICKER>
    anchor: float = 0.0            # 0 = price at start

    def to_dict(self):
        return asdict(self)


@njit(cache=True)
def grid_sim(P, Q, sel_on, sel_off, a0, a1, step, step_pct, target, tgt_pct, K, stop, reset_bars,
             mode, maker, through, miss_p, sides, anchor0, maker_bp, taker_bp, slip_bp, fl, fs, seed):
    """Returns pnl per bar and trades [entry_t, exit_t, j, side, pnl, gross0, level, reason].
    Reasons: 1 target, 2 stop, 3 grid reset, 4 end of window."""
    np.random.seed(seed)
    n, m = P.shape
    pnl = np.zeros(n)
    S = 2 * K + 1                       # slot index = level + K (slot K unused)
    open_ = np.zeros(S, np.int64); sj = np.zeros(S, np.int64); sd = np.zeros(S)
    pe = np.zeros(S); qe = np.zeros(S); tp = np.zeros(S); g0 = np.zeros(S); et = np.zeros(S, np.int64)
    T = np.zeros((400000, 8)); nt = 0
    mk, tk = maker_bp * 1e-4, (taker_bp + slip_bp) * 1e-4
    A = anchor0 if anchor0 > 0 else Q[a0]
    t_anchor = a0
    end = min(a1, n - 1)
    for t in range(a0 + 1, end + 1):
        q, q0 = Q[t], Q[t - 1]
        # mark
        for s in range(S):
            if open_[s]:
                j = sj[s]
                d = sd[s] * ((P[t, j] - P[t - 1, j]) - (q - q0))
                d += -P[t, j] * fl if sd[s] > 0 else P[t, j] * fs
                d += q * fs if sd[s] > 0 else -q * fl
                pnl[t] += d; tp[s] += d
        last = t == end
        # grid reset: beyond max levels, after reset_bars, or end of window
        lvl = (q / A - 1.0) / step if step_pct else (q - A) / step
        reset = last or abs(lvl) >= K + 1 or (reset_bars > 0 and t - t_anchor >= reset_bars)
        for s in range(S):
            if not open_[s]:
                continue
            j = sj[s]
            spread = sd[s] * ((P[t, j] - pe[s]) - (q - qe[s]))
            tg = target * g0[s] if tgt_pct else target
            st = stop * g0[s] if tgt_pct else stop
            why = 0
            if spread >= tg:
                why = 1
            elif st > 0 and spread <= -st:
                why = 2
            elif reset:
                why = 4 if last else 3
            if why:
                cc = (P[t, j] + q) * tk
                pnl[t] -= cc; tp[s] -= cc
                T[nt, 0] = et[s]; T[nt, 1] = t; T[nt, 2] = j; T[nt, 3] = sd[s]; T[nt, 4] = tp[s]
                T[nt, 5] = g0[s]; T[nt, 6] = s - K; T[nt, 7] = why; nt += 1
                open_[s] = 0
        if last:
            break
        if reset:
            A = q; t_anchor = t
            continue
        # entries on fresh crossings
        for k in range(1, K + 1):
            for sgn in (1, -1):
                L = A * (1.0 + sgn * k * step) if step_pct else A + sgn * k * step
                if sgn > 0:
                    crossed = q0 < L and q >= L * (1.0 + through) if maker else q0 < L and q >= L
                else:
                    crossed = q0 > L and q <= L * (1.0 - through) if maker else q0 > L and q <= L
                if not crossed:
                    continue
                s = K + sgn * k
                if open_[s]:
                    continue
                side = sgn * mode                # trend: +1 above the anchor (risk-on pair)
                if sides != 0 and side != sides:
                    continue
                j = sel_on[t] if side > 0 else sel_off[t]
                if j < 0 or P[t, j] != P[t, j]:
                    continue
                if maker and miss_p > 0 and np.random.random() < miss_p:
                    continue
                qfill = L if maker else q
                # pair: side*ticker, -side*QQQ; QQQ leg filled at qfill
                open_[s] = 1; sj[s] = j; sd[s] = side; pe[s] = P[t, j]; qe[s] = qfill; et[s] = t
                g0[s] = P[t, j] + qfill
                cc = P[t, j] * tk + qfill * (mk if maker else tk)
                d0 = -side * (q - qfill)
                pnl[t] += d0 - cc
                tp[s] = d0 - cc
                qe[s] = qfill
    return pnl, T[:nt]


def run_grid(P, Q, sel_on, sel_off, p: GridParams, costs, bpy: float, window=None, seed: int = 7):
    """Wrapper: arrays in, (pnl, trades) out. window=(a, b) bar indexes (grid starts at a)."""
    n = len(Q)
    a0, a1 = window if window else (0, n - 1)
    maker = p.fill == "maker" and p.mode == "trend"
    return grid_sim(np.asarray(P, float), np.asarray(Q, float), np.asarray(sel_on, np.int64),
                    np.asarray(sel_off, np.int64), int(a0), int(min(a1, n - 1)), float(p.step),
                    p.step_mode == "pct", float(p.target), p.target_mode == "pct", int(p.max_levels),
                    float(p.stop), int(p.reset_bars), 1 if p.mode == "trend" else -1, maker,
                    float(p.through_bp) * 1e-4, float(p.miss_p), int(p.sides), float(p.anchor),
                    float(getattr(costs, "maker_bps", 1.5)), float(costs.fee_bps), float(costs.slippage_bps),
                    costs.funding_long_annual / bpy, costs.funding_short_annual / bpy, seed)


def levels(anchor: float, p: GridParams) -> list[dict]:
    """Grid level prices for display."""
    out = []
    for k in range(-p.max_levels, p.max_levels + 1):
        px = anchor * (1 + k * p.step) if p.step_mode == "pct" else anchor + k * p.step
        side = 0 if k == 0 else (1 if k > 0 else -1) * (1 if p.mode == "trend" else -1)
        out.append({"k": k, "px": px, "pair": {1: "long ticker / short QQQ", -1: "short ticker / long QQQ", 0: "anchor"}[side]})
    return out


# ------------------------------------------------------------------ optimized engine (all components)
@dataclass
class EngineParams:
    """The optimized anchored-grid pair engine. Each flag is one component that the ablation turns on/off.

    step: if atr_k > 0 the grid step is atr_k * ATR($, EMA of |dQQQ|) frozen at each (re-)anchor,
    else step_pct * anchor. target / stop are multiples of the frozen step in $ of spread P&L per
    1:1 pair (so targets scale with volatility too)."""
    step_pct: float = 0.01
    atr_k: float = 0.0
    target_x: float = 1.0
    stop_x: float = 0.0
    max_levels: int = 4
    reset_bars: int = 0
    time_stop: int = 0             # close a pair after N bars (0 = off)
    flip_exit: bool = False        # close pairs when the confirmed QQQ regime flips against them
    maker: bool = True
    through_bp: float = 1.0
    miss_p: float = 0.0
    mode: int = 1                  # 1 trend (user's rule), -1 revert

    def to_dict(self):
        return asdict(self)


@njit(cache=True)
def engine_sim(P, Q, sel_on, sel_off, allow_on, allow_off, flip_on, flip_off, atr, a0, a1,
               step_pct, atr_k, target_x, stop_x, K, reset_bars, time_stop, flip_exit, mode, maker,
               through, miss_p, maker_bp, taker_bp, slip_bp, fl, fs, seed):
    """Same pair accounting as grid_sim (1 share ticker vs 1 share QQQ, both legs together), plus:
    per-bar entry permissions (regime / bond / time of day / earnings already folded into allow_* and
    sel_*), ATR-scaled step frozen at each anchor, step-scaled target/stop, time-stop, regime-flip exit.
    Reasons: 1 target, 2 stop, 3 grid reset, 4 end, 5 time-stop, 6 regime flip."""
    np.random.seed(seed)
    n, m = P.shape
    pnl = np.zeros(n)
    S = 2 * K + 1
    open_ = np.zeros(S, np.int64); sj = np.zeros(S, np.int64); sd = np.zeros(S)
    pe = np.zeros(S); qe = np.zeros(S); tp = np.zeros(S); g0 = np.zeros(S); et = np.zeros(S, np.int64)
    stv = np.zeros(S)
    T = np.zeros((400000, 8)); nt = 0
    mk, tk = maker_bp * 1e-4, (taker_bp + slip_bp) * 1e-4
    A = Q[a0]
    step = atr_k * atr[a0] if atr_k > 0 else step_pct * A
    if not (step > 0):
        step = step_pct * A
    t_anchor = a0
    end = min(a1, n - 1)
    for t in range(a0 + 1, end + 1):
        q, q0 = Q[t], Q[t - 1]
        for s in range(S):
            if open_[s]:
                j = sj[s]
                d = sd[s] * ((P[t, j] - P[t - 1, j]) - (q - q0))
                d += -P[t, j] * fl if sd[s] > 0 else P[t, j] * fs
                d += q * fs if sd[s] > 0 else -q * fl
                pnl[t] += d; tp[s] += d
        last = t == end
        lvl = (q - A) / step
        reset = last or abs(lvl) >= K + 1 or (reset_bars > 0 and t - t_anchor >= reset_bars)
        for s in range(S):
            if not open_[s]:
                continue
            j = sj[s]
            spread = sd[s] * ((P[t, j] - pe[s]) - (q - qe[s]))
            why = 0
            if spread >= target_x * stv[s]:
                why = 1
            elif stop_x > 0 and spread <= -stop_x * stv[s]:
                why = 2
            elif time_stop > 0 and t - et[s] >= time_stop:
                why = 5
            elif flip_exit and ((sd[s] > 0 and flip_on[t]) or (sd[s] < 0 and flip_off[t])):
                why = 6
            elif reset:
                why = 4 if last else 3
            if why:
                cc = (P[t, j] + q) * tk
                pnl[t] -= cc; tp[s] -= cc
                T[nt, 0] = et[s]; T[nt, 1] = t; T[nt, 2] = j; T[nt, 3] = sd[s]; T[nt, 4] = tp[s]
                T[nt, 5] = g0[s]; T[nt, 6] = s - K; T[nt, 7] = why; nt += 1
                open_[s] = 0
        if last:
            break
        if reset:
            A = q; t_anchor = t
            ns = atr_k * atr[t] if atr_k > 0 else step_pct * A
            if ns > 0:
                step = ns
            continue
        for k in range(1, K + 1):
            for sgn in (1, -1):
                L = A + sgn * k * step
                if sgn > 0:
                    crossed = q0 < L and q >= L * (1.0 + through) if maker else q0 < L and q >= L
                else:
                    crossed = q0 > L and q <= L * (1.0 - through) if maker else q0 > L and q <= L
                if not crossed:
                    continue
                s = K + sgn * k
                if open_[s]:
                    continue
                side = sgn * mode
                if side > 0 and not allow_on[t]:
                    continue
                if side < 0 and not allow_off[t]:
                    continue
                j = sel_on[t] if side > 0 else sel_off[t]
                if j < 0 or P[t, j] != P[t, j]:
                    continue
                if maker and miss_p > 0 and np.random.random() < miss_p:
                    continue
                qfill = L if maker else q
                open_[s] = 1; sj[s] = j; sd[s] = side; pe[s] = P[t, j]; qe[s] = qfill; et[s] = t
                g0[s] = P[t, j] + qfill; stv[s] = step
                cc = P[t, j] * tk + qfill * (mk if maker else tk)
                d0 = -side * (q - qfill)
                pnl[t] += d0 - cc
                tp[s] = d0 - cc
    return pnl, T[:nt]


def run_engine(P, Q, sel_on, sel_off, allow_on, allow_off, flip_on, flip_off, atr, p: EngineParams, costs,
               bpy: float, window=None, seed: int = 7):
    n = len(Q)
    a0, a1 = window if window else (0, n - 1)
    maker = bool(p.maker and p.mode == 1)
    b = lambda x: np.asarray(x, np.bool_)
    return engine_sim(np.asarray(P, float), np.asarray(Q, float), np.asarray(sel_on, np.int64),
                      np.asarray(sel_off, np.int64), b(allow_on), b(allow_off), b(flip_on), b(flip_off),
                      np.asarray(atr, float), int(a0), int(min(a1, n - 1)), float(p.step_pct), float(p.atr_k),
                      float(p.target_x), float(p.stop_x), int(p.max_levels), int(p.reset_bars), int(p.time_stop),
                      bool(p.flip_exit), int(p.mode), maker, float(p.through_bp) * 1e-4, float(p.miss_p),
                      float(getattr(costs, "maker_bps", 1.5)), float(costs.fee_bps), float(costs.slippage_bps),
                      costs.funding_long_annual / bpy, costs.funding_short_annual / bpy, seed)
