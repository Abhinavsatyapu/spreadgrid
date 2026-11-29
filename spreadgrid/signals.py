"""Streaming statistics: rolling hedge ratios, spread z-score, half-life, regime.

Everything here is *causal*: values at bar t use data up to and including t
only, so the backtest cannot peek into the future.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Sequence

import numpy as np


@dataclass
class SpreadState:
    ready: bool = False
    betas: tuple = ()                # log-price elasticities used to build the spread
    hedge_betas: tuple = ()          # return betas used to size the $ hedge
    alpha: float = float("nan")
    spread: float = float("nan")     # ln(T) - sum(beta_i*ln(H_i)) - alpha   (out-of-sample)
    z: float = float("nan")
    half_life: float = float("nan")  # bars
    corr: float = float("nan")       # corr of target vs first hedge log returns
    r2: float = float("nan")
    spread_vol: float = float("nan")   # per-bar std of spread changes (log-return units)

    @property
    def beta(self) -> float:
        return self.hedge_betas[0] if self.hedge_betas else float("nan")


class RollingSpread:
    """Out-of-sample rolling spread of a target on one or more hedge factors.

    At bar t the regression ln(T) = a + sum b_i ln(H_i) is fitted on bars
    t-L..t-1 only and *applied* to bar t, so the spread is never fitted to the
    point being traded (an in-window residual mean-reverts by construction and
    makes backtests look better than reality). z standardises the spread with
    the mean/std of the previous `zwin` out-of-sample spreads.
    Hedge size uses return betas (cov of log returns), the correct $ hedge.
    """

    def __init__(self, lookback: int, n_factors: int = 1, zwin: Optional[int] = None):
        self.n = lookback
        self.k = n_factors
        self.zwin = zwin or lookback
        self.lt: deque[float] = deque(maxlen=lookback + 1)
        self.lh: list[deque[float]] = [deque(maxlen=lookback + 1) for _ in range(n_factors)]
        self.sp: deque[float] = deque(maxlen=self.zwin + 1)

    def update(self, target_px: float, hedge_pxs: Sequence[float]) -> SpreadState:
        pxs = [target_px, *hedge_pxs]
        if any((p is None) or (not math.isfinite(p)) or p <= 0 for p in pxs):
            return SpreadState()
        self.lt.append(math.log(target_px))
        for d, p in zip(self.lh, hedge_pxs):
            d.append(math.log(p))
        if len(self.lt) <= self.n:
            return SpreadState()
        y_all = np.fromiter(self.lt, float)
        X_all = np.column_stack([np.ones(self.n + 1)] + [np.fromiter(d, float) for d in self.lh])
        y, X = y_all[:-1], X_all[:-1]                 # fit window excludes current bar
        if np.linalg.matrix_rank(X) < X.shape[1]:
            return SpreadState()
        coef, *_ = np.linalg.lstsq(X, y, rcond=None)
        s_now = float(y_all[-1] - X_all[-1] @ coef)
        ss_tot = ((y - y.mean()) ** 2).sum()
        resid = y - X @ coef
        r2 = 1 - (resid ** 2).sum() / ss_tot if ss_tot > 0 else float("nan")
        # return betas on the same window
        ry, RX = np.diff(y), np.diff(X[:, 1:], axis=0)
        RXc = np.column_stack([np.ones(len(ry)), RX])
        rcoef, *_ = np.linalg.lstsq(RXc, ry, rcond=None)
        corr = float(np.corrcoef(ry, RX[:, 0])[0, 1]) if ry.std() > 0 and RX[:, 0].std() > 0 else float("nan")
        prev = np.fromiter(self.sp, float)
        self.sp.append(s_now)
        if len(prev) < self.zwin:
            return SpreadState()
        sd = prev.std(ddof=1)
        if sd <= 1e-12:
            return SpreadState()
        z = (s_now - prev.mean()) / sd
        r0, r1 = prev[:-1] - prev.mean(), np.diff(prev)
        denom = (r0 ** 2).sum()
        phi = (r0 * r1).sum() / denom if denom > 0 else 0.0
        hl = -math.log(2) / math.log1p(phi) if -1 < phi < 0 else float("inf")
        svol = float(np.diff(prev).std(ddof=1)) if len(prev) > 2 else float("nan")
        return SpreadState(True, tuple(float(b) for b in coef[1:]), tuple(float(b) for b in rcoef[1:]),
                           float(coef[0]), s_now, float(z), float(hl), corr, float(r2), svol)


def fast_snapshot(model: "RollingSpread"):
    """Everything peek_spread needs that only changes once a day (coefficients, z stats)."""
    n = model.n
    if len(model.lt) < n or len(model.sp) < model.zwin:
        return None
    y = np.fromiter(model.lt, float)[-n:]
    X = np.column_stack([np.ones(n)] + [np.fromiter(d, float)[-n:] for d in model.lh])
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    ry, RX = np.diff(y), np.diff(X[:, 1:], axis=0)
    rcoef, *_ = np.linalg.lstsq(np.column_stack([np.ones(len(ry)), RX]), ry, rcond=None)
    prev = np.fromiter(model.sp, float)
    sd = prev.std(ddof=1)
    return {"coef": coef, "mean": float(prev.mean()), "sd": float(sd), "beta": float(rcoef[1])} if sd > 1e-12 else None


def fast_z(snap: dict, target_px: float, hedge_pxs) -> float:
    s = math.log(target_px) - snap["coef"][0] - sum(c * math.log(h) for c, h in zip(snap["coef"][1:], hedge_pxs))
    return (s - snap["mean"]) / snap["sd"]


def peek_spread(model: "RollingSpread", target_px: float, hedge_pxs) -> SpreadState:
    """z-score if the bar closed at these prices now — without changing the model."""
    import copy
    return copy.deepcopy(model).update(target_px, hedge_pxs)


class MovingAverage:
    def __init__(self, n: int):
        self.n = n
        self.buf: deque[float] = deque(maxlen=n)

    def update(self, x: float) -> Optional[float]:
        self.buf.append(x)
        return sum(self.buf) / self.n if len(self.buf) == self.n else None


class Regime(str, Enum):
    RISK_ON = "RISK_ON"
    NEUTRAL = "NEUTRAL"
    RISK_OFF = "RISK_OFF"
    UNKNOWN = "UNKNOWN"


@dataclass
class RegimeState:
    regime: Regime = Regime.UNKNOWN
    equity_up: Optional[bool] = None    # QQQ above its MA
    bonds_up: Optional[bool] = None     # IEF above its MA (None if no bond feed)
    stock_bond_corr: float = float("nan")


class RegimeDetector:
    """Risk-on / risk-off from the equity index trend and the bond trend.

    The textbook story is "bonds up = stocks down", but the backtest data shows
    that only holds in some eras (QQQ/IEF weekly corr: -0.41 in 2008-13, +0.23 in
    2022, ~0 in 2023-26). So bonds *confirm* a regime rather than define it:

      RISK_ON  : equity above its MA
      RISK_OFF : equity below MA and bonds above MA (classic flight to quality),
                 or equity below MA while stock/bond correlation is positive
                 (2022-style: nothing hedges, cut risk)
      NEUTRAL  : equity below MA but bonds not confirming (an orderly dip)
    """

    def __init__(self, ma: int, corr_window: int = 26):
        self.eq_ma = MovingAverage(ma)
        self.bd_ma = MovingAverage(ma)
        self.eq: deque[float] = deque(maxlen=corr_window + 1)
        self.bd: deque[float] = deque(maxlen=corr_window + 1)

    def update(self, equity_px: float, bond_px: Optional[float] = None) -> RegimeState:
        m = self.eq_ma.update(equity_px)
        self.eq.append(equity_px)
        eq_up = None if m is None else equity_px > m
        bd_up, corr = None, float("nan")
        if bond_px is not None and bond_px > 0:
            mb = self.bd_ma.update(bond_px)
            self.bd.append(bond_px)
            bd_up = None if mb is None else bond_px > mb
            if len(self.bd) == self.bd.maxlen and len(self.eq) == self.eq.maxlen:
                re = np.diff(np.log(np.fromiter(self.eq, float)))
                rb = np.diff(np.log(np.fromiter(self.bd, float)))
                if re.std() > 0 and rb.std() > 0:
                    corr = float(np.corrcoef(re, rb)[0, 1])
        if eq_up is None:
            return RegimeState(Regime.UNKNOWN, eq_up, bd_up, corr)
        if bond_px is None:
            reg = Regime.RISK_ON if eq_up else Regime.RISK_OFF
        elif eq_up:
            reg = Regime.RISK_ON
        else:
            if bd_up or (math.isfinite(corr) and corr > 0):
                reg = Regime.RISK_OFF
            else:
                reg = Regime.NEUTRAL
        return RegimeState(reg, eq_up, bd_up, corr)
