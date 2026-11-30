"""Stat-arb v2 core (PAPER ONLY): signals, pair statistics and a portfolio simulator shared by the
backtest (research/statarb_v2.py) and the live paper engine (spreadgrid/statarb_live.py).

Spread of a pair (leg A = ticker, leg B = QQQ or a same-sector stock), all causal:
  x = log(A), y = log(B)
  beta_t  hedge ratio, one of
          ret_ols    rolling OLS of log RETURNS over W bars                 (v1)
          ret_kalman scalar Kalman, random-walk beta on returns, memory ~W   (v1 pooled rule)
          lvl_ols    rolling OLS of log PRICE levels over W bars             (Engle-Granger / Vidyamurthy)
          lvl_kalman 2-state Kalman [beta, alpha] on log price levels        (Chan, Algorithmic Trading ch.3)
  s_t     = x_t - beta_t y_t ;  z_t = (s_t - mean_L) / std_L with the last-L-bar moments re-computed with
          today's beta (no fake jump when beta moves).
Rules (sim): long spread (+A, -B) when z <= -z_in, short spread when z >= +z_in; entry "level" (as soon
as the band is crossed) or "cross" (only after z turns back inside the band: avoids catching a falling knife);
exit when |z| is back to z_out on the near side; z stop at |z| >= z_stop (cool-down until |z| < z_in);
time stop k x OU half-life (estimated at entry on the trailing window); hard $ stop per trade; portfolio
max open pairs (largest |z| first). Decide on bar t's close, fill at bar t+1's close; costs per leg per side.
P&L is attributed to the ENTRY bar so a walk-forward fold owns the trades it opened, to their natural exit.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from numba import njit

from .statarb import adf_stat, engle_granger, half_life, hurst, mackinnon_p  # noqa: F401  (re-export)

BETAS = ("ret_kalman", "ret_ols", "lvl_kalman", "lvl_ols")
REASONS = {1: "target (z back)", 2: "z stop", 3: "time stop", 4: "end of data", 5: "$ stop", 6: "risk/kill"}


# ----------------------------------------------------------------- hedge ratios
def _ret(a):
    return np.diff(a, prepend=np.nan)


def beta_ret_ols(x, y, W):
    rx, ry = pd.Series(_ret(x)), pd.Series(_ret(y))
    mp = max(10, W // 2)
    return (rx.rolling(W, min_periods=mp).cov(ry) / ry.rolling(W, min_periods=mp).var()).to_numpy()


@njit(cache=True)
def _kalman_ret(rx, ry, W):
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
        Qk = Rk / max(vy, 1e-12) / (W * W)
        Pp = P + Qk
        K = Pp * ry[t] / (ry[t] * ry[t] * Pp + Rk)
        b = b + K * e
        P = (1 - K * ry[t]) * Pp
        seen += 1
        out[t] = b if seen >= W // 2 else np.nan
    return out


def beta_ret_kalman(x, y, W):
    return _kalman_ret(_ret(x), _ret(y), float(W))


def beta_lvl_ols(x, y, W):
    X, Y = pd.Series(x), pd.Series(y)
    mp = max(20, W // 2)
    return (X.rolling(W, min_periods=mp).cov(Y) / Y.rolling(W, min_periods=mp).var()).to_numpy()


@njit(cache=True)
def _kalman_lvl(x, y, W):
    """Chan (2013) Kalman regression x_t = beta_t y_t + alpha_t + e_t, states random walks.
    delta chosen so the state memory is ~W bars: Vw = delta/(1-delta) I, delta = 1/W^2 scaled; Ve from an
    EWMA of squared forecast errors. Returns beta_t (filtered with data up to t)."""
    n = len(x)
    out = np.full(n, np.nan)
    th0, th1 = 0.0, 0.0            # beta, alpha
    P00, P01, P11 = 1.0, 0.0, 1.0
    a = 2.0 / (W + 1.0)
    Ve = np.nan
    seen = 0
    init = False
    for t in range(n):
        if not (np.isfinite(x[t]) and np.isfinite(y[t])):
            out[t] = th0 if seen >= W // 2 else np.nan
            continue
        if not init:                     # start at beta = 1, alpha = x - y
            th0, th1 = 1.0, x[t] - y[t]
            init = True
        # predict: P += Vw (Vw tuned to memory ~W bars relative to y's scale)
        q = 1.0 / (W * W)
        P00 += q
        P11 += q
        yh = th0 * y[t] + th1
        e = x[t] - yh
        Ve = e * e if not np.isfinite(Ve) else (1 - a) * Ve + a * e * e
        Ve_ = max(Ve, 1e-10)
        # F = [y, 1]; Q = F P F' + Ve
        FP0 = y[t] * P00 + P01
        FP1 = y[t] * P01 + P11
        Qt = FP0 * y[t] + FP1 + Ve_
        K0, K1 = FP0 / Qt, FP1 / Qt
        th0 += K0 * e
        th1 += K1 * e
        P00 -= K0 * FP0
        P01 -= K0 * FP1
        P11 -= K1 * FP1
        seen += 1
        out[t] = th0 if seen >= W // 2 else np.nan
    return out


def beta_lvl_kalman(x, y, W):
    return _kalman_lvl(np.asarray(x, float), np.asarray(y, float), float(W))


BETA_FN = {"ret_ols": beta_ret_ols, "ret_kalman": beta_ret_kalman, "lvl_ols": beta_lvl_ols, "lvl_kalman": beta_lvl_kalman}
BETA_W = {"ret_ols": 140, "ret_kalman": 140, "lvl_ols": 450, "lvl_kalman": 450}   # 60m bars


def zscore(x, y, beta, L):
    X, Y = pd.Series(x), pd.Series(y)
    mp = max(10, L // 2)
    r = lambda s: s.rolling(L, min_periods=mp)  # noqa: E731
    mx, my = r(X).mean().to_numpy(), r(Y).mean().to_numpy()
    vx, vy = r(X).var().to_numpy(), r(Y).var().to_numpy()
    cxy = r(X).cov(Y).to_numpy()
    b = np.asarray(beta, float)
    var = vx - 2 * b * cxy + b * b * vy
    with np.errstate(invalid="ignore", divide="ignore"):
        return ((x - mx) - b * (y - my)) / np.sqrt(np.where(var > 1e-14, var, np.nan))


def signals(A, B, beta: str, L: int, W: int | None = None):
    """(beta_t, z_t, spread_t) for one pair; A, B price arrays (ffilled)."""
    x, y = np.log(np.asarray(A, float)), np.log(np.asarray(B, float))
    b = BETA_FN[beta](x, y, W or BETA_W[beta])
    return b, zscore(x, y, b, L), x - b * y


def rolling_half_life(x, y, beta, win=450, every=7):
    """OU half-life (bars) of the spread over the trailing `win` bars, using the beta known at that bar;
    refreshed every `every` bars (one trading day of 60m bars), forward filled. Causal."""
    n = len(x)
    out = np.full(n, np.nan)
    last = np.nan
    for t in range(win, n, every):
        b = beta[t]
        if np.isfinite(b):
            s = x[t - win + 1:t + 1] - b * y[t - win + 1:t + 1]
            last = half_life(s)
        out[t:t + every] = last
    return out


def johansen_trace(x, y, k=1):
    """Johansen trace statistic for r=0 (two series, constant in the VAR, k-1 lagged differences).
    5% critical value 15.49 (Osterwald-Lenum 1992, case with unrestricted constant)."""
    Z = np.column_stack([x, y])
    Z = Z[np.isfinite(Z).all(1)]
    if len(Z) < 50:
        return float("nan")
    dZ = np.diff(Z, axis=0)
    Z0, Z1 = dZ[k - 1:], Z[k - 1:-1]
    lags = [dZ[k - 1 - i:-i] for i in range(1, k)] if k > 1 else []
    Xr = np.column_stack([np.ones(len(Z0))] + lags)
    def res(M):
        c, *_ = np.linalg.lstsq(Xr, M, rcond=None)
        return M - Xr @ c
    R0, R1 = res(Z0), res(Z1)
    T = len(R0)
    S00, S11, S01 = R0.T @ R0 / T, R1.T @ R1 / T, R0.T @ R1 / T
    try:
        M = np.linalg.solve(S11, S01.T) @ np.linalg.solve(S00, S01)
        ev = np.sort(np.real(np.linalg.eigvals(M)))[::-1]
    except np.linalg.LinAlgError:
        return float("nan")
    ev = np.clip(ev, 0, 0.999999)
    return float(-T * np.sum(np.log(1 - ev)))


# ----------------------------------------------------------------- sizing
def shares_for(mode, A, B, beta, gross=1000.0, vol_scale=None):
    """Signed share quantities (qa, qb) of a LONG spread entered at each bar: +qa of A, -qb of B.
    shares : 1 share A, 1 share B (the user's 1:1 rule; meaningful for QQQ pairs)
    dollar : equal dollars, A notional = B notional = gross/2
    beta   : hedge-ratio dollars, A notional = gross/(1+b), B notional = b*gross/(1+b)  (the z-scored spread)
    vol_scale (optional array) multiplies dollar/beta sizes (vol targeting)."""
    A, B = np.asarray(A, float), np.asarray(B, float)
    if mode == "shares":
        qa, qb = np.ones_like(A), np.ones_like(B)
    elif mode == "dollar":
        qa, qb = gross / 2 / A, gross / 2 / B
    else:
        b = np.clip(np.nan_to_num(np.asarray(beta, float), nan=1.0), 0.25, 4.0)
        qa, qb = gross / (1 + b) / A, b * gross / (1 + b) / B
    if vol_scale is not None and mode != "shares":
        s = np.nan_to_num(vol_scale, nan=1.0)
        qa, qb = qa * s, qb * s
    return qa, qb


# ----------------------------------------------------------------- simulator (K pairs jointly)
@njit(cache=True)
def _sim(A, B, Z, allow, tmax, QA, QB, ty, start, end, ZIN, ZOUT, ZSTOP, MODE, cost, f_long, f_short,
         usd_stop, max_open, delay):
    """A, B, Z, allow, tmax, QA, QB: (n, K). Returns pnl (n, K) attributed to the bar it accrues,
    ent (n, K) entry bar of the position generating it (-1 none), trades (m, 11)."""
    n, K = A.shape
    pnl = np.zeros((n, K))
    pa = np.zeros((n, K))
    ent = np.full((n, K), -1, np.int64)
    tr = np.zeros((n * K // 2 + 4, 12))
    nt = 0
    side = np.zeros(K)
    qa = np.zeros(K); qb = np.zeros(K)
    t_in = np.zeros(K, np.int64)
    tm = np.zeros(K, np.int64)
    acc = np.zeros(K); acca = np.zeros(K)
    ze = np.zeros(K)
    pend = np.zeros(K, np.int64)     # 0 none, +1/-1 open, 9 close
    pend_t = np.zeros(K, np.int64)
    pend_r = np.zeros(K, np.int64)
    cool = np.zeros(K, np.bool_)
    armed = np.zeros(K)
    order = np.zeros(K, np.int64)
    for t in range(max(start, 1), end):
        last = t == end - 1
        nopen = 0
        for k in range(K):
            if side[k] != 0:
                dts = ty[t] - ty[t - 1]
                ga = qa[k] * (A[t, k] - A[t - 1, k]) - (f_long if qa[k] > 0 else -f_short) * abs(qa[k]) * A[t - 1, k] * dts
                gb = qb[k] * (B[t, k] - B[t - 1, k]) - (f_long if qb[k] > 0 else -f_short) * abs(qb[k]) * B[t - 1, k] * dts
                pnl[t, k] += ga + gb
                pa[t, k] += ga
                ent[t, k] = t_in[k]
                acc[k] += ga + gb
                acca[k] += ga
            # fills of orders decided at t - delay
            if pend[k] != 0 and t >= pend_t[k] + delay:
                if pend[k] == 9:
                    c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                    pnl[t, k] -= c; acc[k] -= c; ent[t, k] = t_in[k]
                    pa[t, k] -= cost * abs(qa[k]) * A[t, k]; acca[k] -= cost * abs(qa[k]) * A[t, k]
                    tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]
                    tr[nt, 4] = pend_r[k]; tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 7] = acca[k]
                    tr[nt, 8] = acc[k] - acca[k]; tr[nt, 9] = qa[k]; tr[nt, 10] = qb[k]; tr[nt, 11] = k
                    nt += 1
                    side[k] = 0; qa[k] = 0; qb[k] = 0
                elif side[k] == 0 and not last:
                    s = pend[k]
                    j = pend_t[k]
                    qa[k] = s * QA[j, k]; qb[k] = -s * QB[j, k]
                    if np.isfinite(qa[k]) and np.isfinite(qb[k]) and qa[k] != 0:
                        side[k] = s
                        t_in[k] = t
                        tm[k] = tmax[j, k]
                        c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                        acc[k] = -c; acca[k] = -cost * abs(qa[k]) * A[t, k]
                        pnl[t, k] -= c; pa[t, k] += acca[k]; ent[t, k] = t
                    else:
                        qa[k] = 0; qb[k] = 0
                pend[k] = 0
            if last and side[k] != 0:          # end of data: close at this bar
                c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                pnl[t, k] -= c; acc[k] -= c; ent[t, k] = t_in[k]
                tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]
                tr[nt, 4] = 4; tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 7] = acca[k]
                tr[nt, 8] = acc[k] - acca[k]; tr[nt, 9] = qa[k]; tr[nt, 10] = qb[k]; tr[nt, 11] = k
                nt += 1
                side[k] = 0
            if side[k] != 0 or (pend[k] != 0 and pend[k] != 9):
                nopen += 1
        if last:
            break
        # exits (decided on bar t's close)
        for k in range(K):
            zt = Z[t, k]
            z_in, z_out, z_stop = ZIN[k], ZOUT[k], ZSTOP[k]
            if not np.isfinite(zt):
                continue
            if cool[k] and abs(zt) < z_in:
                cool[k] = False
            if side[k] != 0 and pend[k] == 0:
                r = 0
                if (side[k] == 1 and zt >= -z_out) or (side[k] == -1 and zt <= z_out):
                    r = 1
                elif z_stop > 0 and abs(zt) >= z_stop:
                    r = 2
                elif usd_stop > 0 and acc[k] <= -usd_stop:
                    r = 5
                elif tm[k] > 0 and t - t_in[k] >= tm[k]:
                    r = 3
                if r:
                    pend[k] = 9; pend_t[k] = t; pend_r[k] = r
                    if r == 2 or r == 5:
                        cool[k] = True
        # entries: largest |z| first, subject to max_open
        for k in range(K):
            order[k] = k
        for i in range(1, K):                          # insertion sort by -|z|
            j = i
            while j > 0:
                za = Z[t, order[j]]; zb = Z[t, order[j - 1]]
                va = abs(za) if np.isfinite(za) else -1.0
                vb = abs(zb) if np.isfinite(zb) else -1.0
                if va > vb:
                    tmp = order[j]; order[j] = order[j - 1]; order[j - 1] = tmp
                    j -= 1
                else:
                    break
        for i in range(K):
            k = order[i]
            zt = Z[t, k]
            z_in, z_out, z_stop, mode = ZIN[k], ZOUT[k], ZSTOP[k], MODE[k]
            if not np.isfinite(zt) or side[k] != 0 or pend[k] != 0:
                continue
            want = 0
            if mode == 0:
                if zt <= -z_in:
                    want = 1
                elif zt >= z_in:
                    want = -1
            else:                                      # cross-back confirmation
                if zt <= -z_in:
                    armed[k] = 1
                elif zt >= z_in:
                    armed[k] = -1
                elif armed[k] == 1 and zt > -z_in and zt < -z_out:
                    want = 1
                elif armed[k] == -1 and zt < z_in and zt > z_out:
                    want = -1
                elif abs(zt) <= z_out:
                    armed[k] = 0
                if z_stop > 0 and abs(zt) >= z_stop:
                    armed[k] = 0
            if want == 0 or cool[k] or not allow[t, k]:
                continue
            if max_open > 0 and nopen >= max_open:
                continue
            pend[k] = want; pend_t[k] = t; ze[k] = zt; armed[k] = 0
            nopen += 1
    return pnl, pa, ent, tr[:nt]


TCOLS = ["entry", "exit", "side", "pnl", "reason", "bars", "z_entry", "pnl_a", "pnl_b", "qa", "qb", "k"]


def simulate(A, B, Z, allow, tmax, QA, QB, ty, *, start=0, end=None, z_in=2.0, z_out=0.5, z_stop=4.0,
             entry="level", taker_bps=4.5, slip_bps=3.0, fund_long=0.065, fund_short=0.03, usd_stop=0.0,
             max_open=0, delay=1):
    as2 = lambda a, dt=float: np.ascontiguousarray(np.asarray(a, dt).reshape(len(a), -1))  # noqa: E731
    A, B, Z, QA, QB = as2(A), as2(B), as2(Z), as2(QA), as2(QB)
    allow, tmax = as2(allow, np.bool_), as2(tmax, np.int64)
    end = len(A) if end is None else end
    K = A.shape[1]
    vec = lambda v, dt=float: np.ascontiguousarray(np.broadcast_to(np.asarray(v, dt), (K,)).copy())  # noqa: E731
    mode = vec([0 if e == "level" else 1 for e in np.broadcast_to(np.asarray(entry, object), (K,))], np.int64)
    pnl, pa, ent, tr = _sim(A, B, Z, allow, tmax, QA, QB, np.asarray(ty, float), int(start), int(end),
                            vec(z_in), vec(z_out), vec(z_stop), mode,
                            (taker_bps + slip_bps) * 1e-4, float(fund_long), float(fund_short), float(usd_stop),
                            int(max_open), int(delay))
    return pnl, pa, ent, pd.DataFrame(tr, columns=TCOLS)


def tmax_from_hl(hl, k, L):
    h = np.where(np.isfinite(hl) & (hl > 0), hl, 2.0 * L / k)
    return np.clip(np.round(k * h), 5, 4 * L).astype(np.int64)


def max_drawdown(pnl) -> float:
    eq = np.cumsum(np.nan_to_num(pnl))
    return float((eq - np.maximum.accumulate(np.maximum(eq, 0))).min()) if len(eq) else 0.0


def pair_history(A, B, beta: str, L: int, W: int | None = None, n: int = 500) -> dict:
    """Chart series for one pair over the last n bars: prices, hedge ratio with a +/-2 s.e. band (rolling
    OLS standard error of the return regression), spread s = x - b_t y with its rolling mean and std
    (computed with today's beta, exactly like the z-score), and z."""
    A, B = np.asarray(A, float), np.asarray(B, float)
    x, y = np.log(A), np.log(B)
    W = W or BETA_W[beta]
    b = BETA_FN[beta](x, y, W)
    z = zscore(x, y, b, L)
    X, Y = pd.Series(x), pd.Series(y)
    mp = max(10, L // 2)
    r = lambda s: s.rolling(L, min_periods=mp)  # noqa: E731
    mx, my = r(X).mean().to_numpy(), r(Y).mean().to_numpy()
    var = r(X).var().to_numpy() - 2 * b * r(X).cov(Y).to_numpy() + b * b * r(Y).var().to_numpy()
    sd = np.sqrt(np.where(var > 0, var, np.nan))
    mean = mx - b * my
    spread = x - b * y
    rx, ry = pd.Series(_ret(x)), pd.Series(_ret(y))
    Wr = min(W, 140)
    vry = ry.rolling(Wr, min_periods=Wr // 2).var()
    bo = rx.rolling(Wr, min_periods=Wr // 2).cov(ry) / vry
    res_var = (rx.rolling(Wr, min_periods=Wr // 2).var() - bo * bo * vry).clip(lower=0)
    se = np.sqrt(res_var / ((Wr - 2) * vry)).to_numpy()
    sl = slice(max(0, len(A) - n), len(A))
    return dict(A=A[sl], B=B[sl], beta=b[sl], beta_lo=(b - 2 * se)[sl], beta_hi=(b + 2 * se)[sl],
                spread=spread[sl], mean=mean[sl], sd=sd[sl], z=z[sl])
