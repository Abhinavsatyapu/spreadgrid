"""Statistical-arbitrage pair engine: QQQ vs one high-beta ticker (Hyperliquid perps), PAPER ONLY.

Spread and signal (all causal: a value at bar t uses data up to and including bar t only)
  x = log(ticker), y = log(QQQ)
  beta_t  rolling hedge ratio from log RETURNS: OLS over W bars ("ols"), or a scalar Kalman filter
          with a random-walk beta whose memory is ~W bars ("kalman"); EWMA beta is also provided.
  s_t     = x_t - beta_t * y_t
  z_t     = (s_t - mean_L(s)) / std_L(s), where mean/std are over the last L bars of the spread
          re-computed with TODAY's beta (so a beta update does not create a fake jump in s):
          mean_L(s) = mean(x) - b mean(y), var_L(s) = var(x) - 2 b cov(x,y) + b^2 var(y).

Rules (simulate()):
  enter long spread  (long ticker / short QQQ) when z <= -z_in
  enter short spread (short ticker / long QQQ) when z >= +z_in
  exit when the spread is back: long exits at z >= -z_out, short exits at z <= +z_out
  stop when |z| >= z_stop (then no re-entry until |z| < z_in), time stop after t_max bars
  orders are decided on bar t's close and filled at bar t+delay's close (default delay=1), taker on
  both legs; one position per pair; flat at the end of every evaluation window.
Sizing: "shares" = 1 ticker share vs 1 QQQ share (the user's standing rule); "beta" = beta-neutral side
comparison: ticker notional = one QQQ share's notional, QQQ shares = beta (fractional, perps).
Costs per leg per side: taker fee + slippage (bp of notional). Funding on calendar time held: long
notional pays fund_long/yr, short notional receives fund_short/yr.
Analysis helpers: ADF / Engle-Granger with MacKinnon (1994) p-values, OU half-life, Hurst exponent.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
from numba import njit
from scipy.stats import norm

# ----------------------------------------------------------------- MacKinnon (1994) p-values
# constant-only regression ("c"); index 0 = N=1 (ADF), index 1 = N=2 (Engle-Granger, two series)
_TAU_MAX = [2.74, 0.92]
_TAU_MIN = [-18.83, -18.86]
_TAU_STAR = [-1.61, -2.62]
_SMALLP = [np.array([2.1659, 1.4412, 3.8269]) * [1, 1, 1e-2], np.array([2.92, 1.5012, 3.9796]) * [1, 1, 1e-2]]
_LARGEP = [np.array([1.7339, 9.3202, -1.2745, -1.0368]) * [1, 1e-1, 1e-1, 1e-2],
           np.array([2.1945, 6.4695, -2.9198, -4.2377]) * [1, 1e-1, 1e-1, 1e-2]]


def mackinnon_p(stat: float, n_series: int = 1) -> float:
    k = n_series - 1
    if not np.isfinite(stat):
        return float("nan")
    if stat > _TAU_MAX[k]:
        return 1.0
    if stat < _TAU_MIN[k]:
        return 0.0
    c = _SMALLP[k] if stat <= _TAU_STAR[k] else _LARGEP[k]
    return float(norm.cdf(np.polyval(c[::-1], stat)))


def _adf_fixed(s: np.ndarray, p: int) -> float:
    ds = np.diff(s)
    yv = ds[p:]
    X = np.column_stack([s[p:-1], np.ones(len(yv))] + [ds[p - i:-i] for i in range(1, p + 1)])
    coef, *_ = np.linalg.lstsq(X, yv, rcond=None)
    r = yv - X @ coef
    sig2 = float(r @ r) / (len(yv) - X.shape[1])
    return float(coef[0] / math.sqrt(sig2 * np.linalg.inv(X.T @ X)[0, 0]))


def adf_stat(s: np.ndarray, maxlag: int | None = None) -> tuple[float, int]:
    """ADF t-stat (constant, no trend), lag chosen by AIC up to maxlag (Schwert rule by default)."""
    s = np.asarray(s, float)
    s = s[np.isfinite(s)]
    n = len(s)
    if n < 20:
        return float("nan"), 0
    if maxlag is None:
        maxlag = int(math.ceil(12 * (n / 100) ** 0.25))
    maxlag = max(0, min(maxlag, n // 4))
    ds = np.diff(s)
    best = (np.inf, float("nan"), 0)
    nobs = len(ds) - maxlag
    for p in range(maxlag + 1):
        yv = ds[maxlag:]
        cols = [s[maxlag:-1], np.ones(nobs)] + [ds[maxlag - i:-i] for i in range(1, p + 1)]
        X = np.column_stack(cols)
        coef, *_ = np.linalg.lstsq(X, yv, rcond=None)
        r = yv - X @ coef
        ssr = float(r @ r)
        k = X.shape[1]
        aic = nobs * math.log(ssr / nobs) + 2 * k
        if aic < best[0]:
            sig2 = ssr / (nobs - k)
            try:
                se = math.sqrt(sig2 * np.linalg.inv(X.T @ X)[0, 0])
            except np.linalg.LinAlgError:
                continue
            best = (aic, coef[0] / se, p)
    p = int(best[2])
    if p < maxlag:                       # re-estimate the chosen lag on the full sample (as statsmodels)
        return _adf_fixed(s, p), p
    return float(best[1]), p


def adf_p(s, maxlag=None) -> float:
    return mackinnon_p(adf_stat(s, maxlag)[0], 1)


def engle_granger(x: np.ndarray, y: np.ndarray, maxlag: int | None = None) -> dict:
    """Cointegration of log prices: x = a + b y + e, ADF on e with the 2-series MacKinnon p-value."""
    m = np.isfinite(x) & np.isfinite(y)
    x, y = np.asarray(x, float)[m], np.asarray(y, float)[m]
    if len(x) < 30:
        return dict(beta=float("nan"), p=float("nan"), stat=float("nan"), resid=np.array([]))
    X = np.column_stack([np.ones(len(y)), y])
    (a, b), *_ = np.linalg.lstsq(X, x, rcond=None)
    e = x - a - b * y
    st, _ = adf_stat(e, maxlag)
    return dict(beta=float(b), p=mackinnon_p(st, 2), stat=st, resid=e)


def half_life(s: np.ndarray) -> float:
    """OU half-life in bars from ds_t = a + k s_{t-1}: hl = -ln2 / ln(1 + k); inf if not reverting."""
    s = np.asarray(s, float)
    s = s[np.isfinite(s)]
    if len(s) < 20:
        return float("nan")
    X = np.column_stack([np.ones(len(s) - 1), s[:-1]])
    (_, k), *_ = np.linalg.lstsq(X, np.diff(s), rcond=None)
    if k >= 0 or k <= -1:
        return float("inf") if k >= 0 else 0.5
    return float(-math.log(2) / math.log(1 + k))


def hurst(s: np.ndarray, max_lag: int = 50) -> float:
    """Hurst exponent from std of lagged differences: std(s_{t+l}-s_t) ~ l^H (H<0.5 mean-reverting)."""
    s = np.asarray(s, float)
    s = s[np.isfinite(s)]
    lags = np.unique(np.linspace(2, min(max_lag, len(s) // 4), 20).astype(int))
    lags = lags[lags >= 2]
    if len(lags) < 3:
        return float("nan")
    tau = np.array([np.std(s[l:] - s[:-l]) for l in lags])
    ok = tau > 0
    return float(np.polyfit(np.log(lags[ok]), np.log(tau[ok]), 1)[0])


# ----------------------------------------------------------------- betas and z-score
def beta_ols(x: np.ndarray, y: np.ndarray, W: int) -> np.ndarray:
    rx, ry = pd.Series(np.diff(x, prepend=np.nan)), pd.Series(np.diff(y, prepend=np.nan))
    cov = rx.rolling(W, min_periods=max(10, W // 2)).cov(ry)
    var = ry.rolling(W, min_periods=max(10, W // 2)).var()
    return (cov / var).to_numpy()


def beta_ewma(x: np.ndarray, y: np.ndarray, W: int) -> np.ndarray:
    rx, ry = pd.Series(np.diff(x, prepend=np.nan)), pd.Series(np.diff(y, prepend=np.nan))
    cov = rx.ewm(halflife=W / 2, min_periods=max(10, W // 2)).cov(ry)
    var = ry.ewm(halflife=W / 2, min_periods=max(10, W // 2)).var()
    return (cov / var).to_numpy()


@njit(cache=True)
def _kalman(rx, ry, W):
    n = len(rx)
    out = np.full(n, np.nan)
    b, P, R = 1.0, 1.0, np.nan
    a = 2.0 / (W + 1.0)
    vy = np.nan
    seen = 0
    for t in range(n):
        if not (np.isfinite(rx[t]) and np.isfinite(ry[t])):
            out[t] = b if seen >= W // 2 else np.nan
            continue
        vy = ry[t] * ry[t] if not np.isfinite(vy) else (1 - a) * vy + a * ry[t] * ry[t]
        e = rx[t] - b * ry[t]
        R = e * e if not np.isfinite(R) else (1 - a) * R + a * e * e
        Rk = max(R, 1e-12)
        Qk = Rk / max(vy, 1e-12) / (W * W)        # random-walk beta: memory ~W bars
        Pp = P + Qk
        K = Pp * ry[t] / (ry[t] * ry[t] * Pp + Rk)
        b = b + K * e
        P = (1 - K * ry[t]) * Pp
        seen += 1
        out[t] = b if seen >= W // 2 else np.nan
    return out


def beta_kalman(x: np.ndarray, y: np.ndarray, W: int) -> np.ndarray:
    return _kalman(np.diff(x, prepend=np.nan), np.diff(y, prepend=np.nan), float(W))


BETA_FN = {"ols": beta_ols, "kalman": beta_kalman, "ewma": beta_ewma}


def zscore(x: np.ndarray, y: np.ndarray, beta: np.ndarray, L: int) -> np.ndarray:
    """z of s = x - beta_t y against its last-L-bar mean/std, all re-computed with today's beta."""
    X, Y = pd.Series(x), pd.Series(y)
    mp = max(10, L // 2)
    mx, my = X.rolling(L, min_periods=mp).mean().to_numpy(), Y.rolling(L, min_periods=mp).mean().to_numpy()
    vx, vy = X.rolling(L, min_periods=mp).var().to_numpy(), Y.rolling(L, min_periods=mp).var().to_numpy()
    cxy = X.rolling(L, min_periods=mp).cov(Y).to_numpy()
    b = beta
    var = vx - 2 * b * cxy + b * b * vy
    with np.errstate(invalid="ignore", divide="ignore"):
        z = ((x - mx) - b * (y - my)) / np.sqrt(np.where(var > 1e-14, var, np.nan))
    return z


# ----------------------------------------------------------------- simulator
@dataclass(frozen=True)
class SAParams:
    beta: str = "ols"         # ols | kalman
    W: int = 60               # beta window (bars)
    L: int = 60               # z-score lookback (bars)
    z_in: float = 2.0
    z_out: float = 0.0
    z_stop: float = 4.0       # 0 = off
    t_max: int = 0            # time stop in bars (0 = off); research sets it to k * half-life
    regime: bool = False      # entries only while rolling corr(QQQ, TLT) < 0
    sizing: str = "shares"    # shares (1:1) | beta (beta-neutral, side comparison)
    delay: int = 1


@dataclass(frozen=True)
class SACosts:
    taker_bps: float = 4.5
    slip_bps: float = 3.0
    fund_long: float = 0.065
    fund_short: float = 0.03

    @property
    def per_side(self) -> float:
        return (self.taker_bps + self.slip_bps) * 1e-4


# trade record columns
TCOLS = ["entry", "exit", "side", "pnl", "pnl_stock", "pnl_qqq", "reason", "bars", "sh_t", "sh_q", "z_entry"]
REASONS = {1: "target (z back)", 2: "z stop", 3: "time stop", 4: "end of window"}


@njit(cache=True)
def _exec(S, tr, t, P, Q, beta, sizing, cost):
    """Fill the pending order at bar t's close. S = [side, st, sq, t_in, pend, pend_t, reason, acc_s,
    acc_q, z_e, nt]; returns (stock cost, qqq cost) booked at bar t."""
    pend = int(S[4])
    cs = 0.0
    cq = 0.0
    if pend == 9 and S[0] != 0:
        cs = cost * abs(S[1]) * P[t]
        cq = cost * abs(S[2]) * Q[t]
        S[7] -= cs
        S[8] -= cq
        k = int(S[10])
        tr[k, 0] = S[3]; tr[k, 1] = t; tr[k, 2] = S[0]
        tr[k, 3] = S[7] + S[8]; tr[k, 4] = S[7]; tr[k, 5] = S[8]
        tr[k, 6] = S[6]; tr[k, 7] = t - S[3]; tr[k, 8] = S[1]; tr[k, 9] = S[2]; tr[k, 10] = S[9]
        S[10] += 1
        S[0] = 0; S[1] = 0.0; S[2] = 0.0
    elif (pend == 1 or pend == -1) and S[0] == 0:
        if sizing == 0:
            a = 1.0
            b = 1.0
        else:
            a = Q[t] / P[t]
            bb = beta[int(S[5])]
            if not np.isfinite(bb):
                bb = 1.0
            b = min(max(bb, 0.2), 5.0)
        S[0] = pend
        S[1] = pend * a
        S[2] = -pend * b
        cs = cost * abs(S[1]) * P[t]
        cq = cost * abs(S[2]) * Q[t]
        S[7] = -cs
        S[8] = -cq
        S[3] = t
    S[4] = 0
    return cs, cq


@njit(cache=True)
def _sim(P, Q, z, beta, allow, tyears, start, end, z_in, z_out, z_stop, t_max, sizing, delay,
         cost, f_long, f_short):
    n = len(P)
    ps = np.zeros(n)
    pq = np.zeros(n)
    tr = np.zeros((n // 2 + 2, 11))
    S = np.zeros(11)
    cool = False
    for t in range(max(start, 1), end):
        side = S[0]
        # mark-to-market + funding of the open position from t-1 to t
        if side != 0:
            st, sq = S[1], S[2]
            dts = tyears[t] - tyears[t - 1]
            gs = st * (P[t] - P[t - 1]) - (f_long if st > 0 else -f_short) * abs(st) * P[t - 1] * dts
            gq = sq * (Q[t] - Q[t - 1]) - (f_long if sq > 0 else -f_short) * abs(sq) * Q[t - 1] * dts
            ps[t] += gs
            pq[t] += gq
            S[7] += gs
            S[8] += gq
        last = t == end - 1
        # fill an order decided on an earlier bar (delay >= 1); no new position on the last bar
        if S[4] != 0 and t >= S[5] + delay:
            if S[4] == 9 or not last:
                cs, cq = _exec(S, tr, t, P, Q, beta, sizing, cost)
                ps[t] -= cs
                pq[t] -= cq
            else:
                S[4] = 0
        if last:                                  # forced flat at the end of the window
            if S[0] != 0:
                S[4] = 9; S[6] = 4
                cs, cq = _exec(S, tr, t, P, Q, beta, sizing, cost)
                ps[t] -= cs
                pq[t] -= cq
            break
        # decide on bar t's close
        zt = z[t]
        if not np.isfinite(zt):
            continue
        if cool and abs(zt) < z_in:
            cool = False
        if S[4] != 0:
            continue
        if S[0] == 0:
            if not cool and allow[t] and np.isfinite(P[t]) and np.isfinite(Q[t]):
                if zt <= -z_in:
                    S[4] = 1; S[5] = t; S[9] = zt
                elif zt >= z_in:
                    S[4] = -1; S[5] = t; S[9] = zt
        else:
            reason = 0
            if (S[0] == 1 and zt >= -z_out) or (S[0] == -1 and zt <= z_out):
                reason = 1
            elif z_stop > 0 and abs(zt) >= z_stop:
                reason = 2
            elif t_max > 0 and t - S[3] >= t_max:
                reason = 3
            if reason != 0:
                S[4] = 9; S[5] = t; S[6] = reason
                if reason >= 2:
                    cool = True
        if delay == 0 and S[4] != 0:              # fill on the signal bar's own close
            cs, cq = _exec(S, tr, t, P, Q, beta, sizing, cost)
            ps[t] -= cs
            pq[t] -= cq
    return ps + pq, ps, pq, tr[:int(S[10])]


def simulate(P, Q, z, beta, allow, tyears, p: SAParams, costs: SACosts = SACosts(), start: int = 0,
             end: int | None = None):
    """Returns (pnl, pnl_stock, pnl_qqq, trades DataFrame). pnl arrays are per bar, mark-to-market."""
    n = len(P)
    end = n if end is None else end
    allow = np.ones(n, np.bool_) if allow is None else np.asarray(allow, np.bool_)
    pnl, ps, pq, tr = _sim(np.asarray(P, float), np.asarray(Q, float), np.asarray(z, float),
                           np.asarray(beta, float), allow, np.asarray(tyears, float), int(start), int(end),
                           float(p.z_in), float(p.z_out), float(p.z_stop), int(p.t_max),
                           0 if p.sizing == "shares" else 1, int(p.delay), costs.per_side,
                           costs.fund_long, costs.fund_short)
    return pnl, ps, pq, pd.DataFrame(tr, columns=TCOLS)


def signals(ticker: pd.Series, qqq: pd.Series, beta: str, W: int, L: int):
    """(beta_t, z_t) arrays for one pair."""
    x, y = np.log(ticker.to_numpy(float)), np.log(qqq.to_numpy(float))
    b = BETA_FN[beta](x, y, W)
    return b, zscore(x, y, b, L)


def years(idx: pd.DatetimeIndex) -> np.ndarray:
    i = idx.tz_localize(None) if idx.tz is not None else idx
    return (i - i[0]).total_seconds().to_numpy() / (365.25 * 86400)


def max_drawdown(pnl: np.ndarray) -> float:
    eq = np.cumsum(np.nan_to_num(pnl))
    return float((eq - np.maximum.accumulate(np.maximum(eq, 0))).min()) if len(eq) else 0.0
