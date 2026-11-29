"""Vectorised, strictly causal research core: rolling/Kalman hedge ratios, out-of-sample spread
z-scores, and a fast pair simulator with next-close fills, costs, borrow and perp funding.

Why this exists
  * The bar-by-bar Engine refits a least-squares regression on every bar for every ticker
    (O(N x lookback) per ticker) - ~5 minutes for the 100-ticker book. The same numbers come out
    of rolling moments in O(N), so a 100-ticker x 600-rule walk-forward runs in minutes.
  * Every statistic at bar t uses bars <= t-1 for the fit and bar t only as the point being
    scored (out-of-sample), exactly like signals.RollingSpread. tests/test_vector.py checks the
    two agree, and that shuffling the future never changes the past.

Timing convention (same as the Engine's fill_mode="next_close"):
  signal decided on the close of bar t  ->  filled at the close of bar t+1  ->  P&L from t+1 on.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict, field
from typing import Optional

import numpy as np
import pandas as pd

try:                                    # optional JIT; pure-python fallback gives identical results
    from numba import njit
except Exception:                       # pragma: no cover
    def njit(*a, **k):
        if a and callable(a[0]):
            return a[0]
        return lambda f: f


# ---------------------------------------------------------------- hedge ratio + spread
def rolling_spread(target: pd.Series, hedge: pd.Series, lookback: int = 252, zwin: int = 0,
                   method: str = "ols", kalman_delta: float = 1e-4) -> pd.DataFrame:
    """Out-of-sample spread z-score of ln(target) on ln(hedge).

    method "ols":    rolling OLS on the previous `lookback` bars (t-L .. t-1), applied to bar t
    method "kalman": time-varying (alpha, beta) random walk, the PREDICTED state (before seeing
                     bar t) is applied to bar t; `kalman_delta` = state drift per bar
    Returns columns: spread, z, beta_lvl (log-price elasticity), beta (return beta for $ hedge,
    rolling, previous bars only), corr (return correlation, previous bars only).
    """
    zwin = zwin or lookback
    df = pd.concat([target, hedge], axis=1, keys=["t", "h"]).dropna()
    df = df[(df.t > 0) & (df.h > 0)]
    y, x = np.log(df.t), np.log(df.h)
    if method == "ols":
        cov = x.rolling(lookback).cov(y).shift(1)
        var = x.rolling(lookback).var().shift(1)
        b = cov / var
        a = y.rolling(lookback).mean().shift(1) - b * x.rolling(lookback).mean().shift(1)
        spread = y - a - b * x
    elif method == "distance":
        # Gatev-Goetzmann-Rouwenhorst (2006): normalised prices, no regression (beta = 1)
        b = pd.Series(1.0, y.index)
        spread = y - x
    elif method == "kalman":
        a_arr, b_arr, s_arr, q_arr = _kalman(y.to_numpy(), x.to_numpy(), kalman_delta, lookback)
        a, b = pd.Series(a_arr, y.index), pd.Series(b_arr, y.index)
        spread = pd.Series(s_arr, y.index)
    else:
        raise ValueError(f"unknown beta method {method}")
    if method == "kalman":
        # Chan (2013) ch.3: z = forecast error / its predicted std (both from the predicted state)
        z = spread / pd.Series(np.sqrt(q_arr), y.index)
    else:
        m = spread.rolling(zwin).mean().shift(1)
        sd = spread.rolling(zwin).std().shift(1)
        z = (spread - m) / sd.where(sd > 1e-12)
    ry, rx = y.diff(), x.diff()
    rb = (rx.rolling(lookback - 1).cov(ry) / rx.rolling(lookback - 1).var()).shift(1)
    rc = rx.rolling(lookback - 1).corr(ry).shift(1)
    return pd.DataFrame({"spread": spread, "z": z, "beta_lvl": b, "beta": rb, "corr": rc,
                         "px": df.t, "hpx": df.h})


@njit(cache=True)
def _kalman(y, x, delta, burn):
    n = len(y)
    a_out = np.full(n, np.nan)
    b_out = np.full(n, np.nan)
    s_out = np.full(n, np.nan)
    q_out = np.full(n, np.nan)
    th0, th1 = 0.0, 0.0
    p00, p01, p11 = 1.0, 0.0, 1.0
    q = delta / (1.0 - delta)
    r = 1e-3
    for t in range(n):
        p00 += q
        p11 += q                                   # predict: random-walk state
        e = y[t] - (th0 + th1 * x[t])              # innovation with the PREDICTED state (OOS)
        s = p00 + 2 * x[t] * p01 + x[t] * x[t] * p11 + r
        if t >= burn:
            a_out[t], b_out[t], s_out[t], q_out[t] = th0, th1, e, s
        k0 = (p00 + x[t] * p01) / s
        k1 = (p01 + x[t] * p11) / s
        th0 += k0 * e
        th1 += k1 * e
        n00 = p00 - k0 * (p00 + x[t] * p01)
        n01 = p01 - k0 * (p01 + x[t] * p11)
        n11 = p11 - k1 * (p01 + x[t] * p11)
        p00, p01, p11 = n00, n01, n11
        r = 0.99 * r + 0.01 * e * e                # adaptive observation noise
    return a_out, b_out, s_out, q_out


# ---------------------------------------------------------------- rules + costs
@dataclass(frozen=True)
class Rules:
    mode: str = "momentum"          # "momentum": trade in the direction of z | "reversion": fade z
    side: str = "long"              # "long": long stock/short hedge only | "short" | "both"
    entry_z: float = 1.0
    exit_z: float = 0.5             # momentum: exit when z falls back to this; reversion: |z| <= this
    stop_z: float = 0.0             # reversion only: flatten when |z| >= stop (0 = off)
    max_hold: int = 0               # time stop in bars (0 = off)
    confirm: int = 1                # bars the entry condition must hold in a row
    lookback: int = 252
    zwin: int = 0
    beta: str = "ols"               # signal family label: "ols" | "kalman" | "distance" | "ou"
    beta_min: float = 0.3
    beta_max: float = 5.0
    regime_ma: int = 0              # >0: long-stock entries only when QQQ > its MA (0 = off)
    regime_side: str = "long"       # "long": the filter gates long-stock entries only;
                                    # "both": long stock only in a QQQ uptrend, short stock only in a downtrend
    exit_z_short: float = float("nan")  # asymmetric exit for short-spread trades (A&L 2010: 0.75)
    max_half_life: float = 0.0      # >0: enter only if the spread's OU half-life (bars) is below
    adf_max: float = 0.0            # <0: enter only if Engle-Granger ADF t-stat < this (-3.37 = 5%)
    max_hurst: float = 0.0          # >0: enter only if the spread's Hurst exponent is below
    hl_stop: float = 0.0            # >0: time stop at hl_stop x half-life (measured at entry)

    def key(self) -> str:
        k = ("{mode}/{side} e{entry_z} x{exit_z} s{stop_z} h{max_hold} c{confirm} L{lookback} "
             "{beta} r{regime_ma}").format(**asdict(self))
        if self.regime_ma and self.regime_side == "both":
            k += " trend=both"
        for f, tag in (("exit_z_short", "xs"), ("max_half_life", "hl<"), ("adf_max", "adf<"),
                       ("max_hurst", "H<"), ("hl_stop", "hlx")):
            v = getattr(self, f)
            if v == v and v != 0:
                k += f" {tag}{v}"
        return k


@dataclass(frozen=True)
class Sizing:
    method: str = "shares"          # "shares": fixed share counts | "notional": $ per leg | "beta": $ beta-hedged
    unit_shares: float = 1.0        # target shares per pair (method "shares")
    hedge_shares: float = 1.0       # hedge shares per pair (method "shares") -> 1 MU : 1 QQQ
    unit_notional: float = 10_000.0 # target $ per pair (methods "notional" / "beta")
    rebalance_band: float = 0.0     # >0 (notional/beta): resize a leg when its $ drifts > band from target


@dataclass(frozen=True)
class Costs:
    slippage_bps: float = 5.0       # per side, on traded notional
    fee_bps: float = 0.0            # exchange fee per side (Hyperliquid taker ~4.5 bps)
    commission_per_share: float = 0.005
    commission_min: float = 1.0     # IBKR fixed pricing minimum per order
    borrow_annual: float = 0.005    # on short stock notional (equities)
    funding_long_annual: float = 0.0   # perps: annualised funding PAID on long notional
    funding_short_annual: float = 0.0  # perps: annualised funding RECEIVED on short notional
    bars_per_year: int = 252

    @staticmethod
    def equities() -> "Costs":
        return Costs()

    @staticmethod
    def perps() -> "Costs":
        """Hyperliquid HIP-3 stock perps (Nov 2026): taker 4.5 bps, ~3 bps slippage, no per-order
        minimum; funding averaged ~+5-6%/yr on MU and XYZ100 (longs pay, shorts receive). We charge
        longs 6.5% and credit shorts only 3% (conservative)."""
        return Costs(slippage_bps=3.0, fee_bps=4.5, commission_per_share=0.0, commission_min=0.0,
                     borrow_annual=0.0, funding_long_annual=0.065, funding_short_annual=0.03)


# ---------------------------------------------------------------- simulator
_MODE = {"momentum": 0, "reversion": 1}
_SIDE = {"long": 1, "short": -1, "both": 0}


@njit(cache=True)
def _signal(z, beta, regime_ok, allow, mode, side, entry, exit_, stop, max_hold, confirm, bmin, bmax,
            exit_s, hl, hl_stop, reg_short=False):
    n = len(z)
    d = np.zeros(n)
    pos, held, streak_l, streak_s = 0, 0, 0, 0
    limit = 0.0
    for t in range(n):
        zt = z[t]
        if zt != zt:                                # nan -> keep state, no new entries
            d[t] = pos
            if pos != 0:
                held += 1
            continue
        bt = beta[t]
        ok_b = (bt == bt) and (abs(bt) >= bmin) and (abs(bt) <= bmax)
        # direction implied by z: +1 = long stock / short hedge
        if mode == 0:
            want_l, want_s = zt >= entry, zt <= -entry
        else:
            want_l, want_s = zt <= -entry, zt >= entry
        streak_l = streak_l + 1 if want_l else 0
        streak_s = streak_s + 1 if want_s else 0
        stopped = False
        if pos != 0:
            held += 1
            out = False
            if mode == 0:
                out = (zt <= exit_) if pos > 0 else (zt >= -exit_s)
            else:
                out = (zt >= -exit_) if pos > 0 else (zt <= exit_s)
                if stop > 0 and abs(zt) >= stop:
                    out, stopped = True, True
            if max_hold > 0 and held >= max_hold:
                out, stopped = True, True
            if limit > 0 and held >= limit:
                out, stopped = True, True
            if out:
                pos, held = 0, 0
        if pos == 0 and ok_b and allow[t] and not stopped:     # no re-entry on a stop bar
            if side >= 0 and streak_l >= confirm and regime_ok[t]:
                pos, held = 1, 0
            elif side <= 0 and streak_s >= confirm and (not reg_short or not regime_ok[t]):
                pos, held = -1, 0
            if pos != 0:
                h = hl[t]
                limit = hl_stop * h if (hl_stop > 0 and h == h and h > 0) else 0.0
        d[t] = pos
    return d


def simulate(sig: pd.DataFrame, rules: Rules, sizing: Sizing = Sizing(), costs: Costs = Costs(),
             regime: Optional[pd.Series] = None, start=None, allow: Optional[pd.Series] = None,
             signal: Optional[pd.Series] = None) -> dict:
    """P&L of one pair. `sig` is rolling_spread() output. Quantities are fixed at the fill (no
    intra-trade resizing). Returns daily pnl Series, positions and a trade list."""
    s = sig
    if start is not None:
        s = s.loc[start:]
    z = s.z.to_numpy(float)
    b = s.beta.to_numpy(float)
    reg = np.ones(len(s), dtype=np.bool_) if regime is None or rules.regime_ma == 0 else \
        regime.reindex(s.index).fillna(False).to_numpy(np.bool_)
    alw = np.ones(len(s), dtype=np.bool_) if allow is None else \
        allow.reindex(s.index).fillna(False).to_numpy(np.bool_)
    alw = alw & entry_filters(s, rules)
    hl = s["half_life"].to_numpy(float) if "half_life" in s else np.full(len(s), np.nan)
    xs = rules.exit_z if (rules.exit_z_short is None or rules.exit_z_short != rules.exit_z_short) else rules.exit_z_short
    if signal is not None:
        d = signal.reindex(s.index).fillna(0.0).to_numpy(float)
    else:
        d = _signal(z, b, reg, alw, _MODE[rules.mode], _SIDE[rules.side], rules.entry_z, rules.exit_z,
                    rules.stop_z, rules.max_hold, rules.confirm, rules.beta_min, rules.beta_max,
                    xs, hl, rules.hl_stop, bool(rules.regime_ma and rules.regime_side == "both"))
    pt, ph = s.px.to_numpy(float), s.hpx.to_numpy(float)
    pnl, qt, qh, trades = _book(d, pt, ph, b, sizing.method == "shares", sizing.method == "beta",
                                sizing.unit_shares, sizing.hedge_shares, sizing.unit_notional,
                                costs.slippage_bps + costs.fee_bps, costs.commission_per_share,
                                costs.commission_min, costs.borrow_annual, costs.funding_long_annual,
                                costs.funding_short_annual, costs.bars_per_year, sizing.rebalance_band)
    idx = s.index
    ntr = int((trades[:, 0] >= 0).sum())
    tr = pd.DataFrame(trades[:ntr], columns=["i_open", "i_close", "side", "q_t", "q_h", "pnl"])
    if len(tr):
        tr["opened"] = idx[tr.i_open.astype(int)]
        tr["closed"] = [idx[int(i)] if i >= 0 else pd.NaT for i in tr.i_close]
    return {"pnl": pd.Series(pnl, idx), "signal": pd.Series(d, idx), "q_t": pd.Series(qt, idx),
            "q_h": pd.Series(qh, idx), "trades": tr}


@njit(cache=True)
def _book(d, pt, ph, beta, by_shares, by_beta, ush, hsh, unit, bps, cps, cmin, borrow, fl, fs, bpy, band):
    n = len(d)
    pnl = np.zeros(n)
    qt_a = np.zeros(n)
    qh_a = np.zeros(n)
    trades = np.full((n // 2 + 2, 6), -1.0)
    ntr = 0
    qt, qh, cur = 0.0, 0.0, 0.0
    trade_pnl = 0.0
    for t in range(1, n):
        # mark-to-market of the position held over (t-1, t]
        g = qt * (pt[t] - pt[t - 1]) + qh * (ph[t] - ph[t - 1])
        carry = 0.0
        for q, p in ((qt, pt[t - 1]), (qh, ph[t - 1])):
            if q > 0:
                carry -= q * p * fl / bpy
            elif q < 0:
                carry += (-q) * p * fs / bpy
        if qt < 0:
            carry -= (-qt) * pt[t - 1] * borrow / bpy
        pnl[t] += g + carry
        trade_pnl += g + carry
        # the decision taken at the close of t-1 fills at the close of t
        want = d[t - 1]
        if want != cur:
            # close
            if cur != 0:
                c = _cost(qt, pt[t], bps, cps, cmin) + _cost(qh, ph[t], bps, cps, cmin)
                pnl[t] -= c
                trade_pnl -= c
                trades[ntr - 1, 1] = t
                trades[ntr - 1, 5] = trade_pnl
                qt, qh = 0.0, 0.0
            if want != 0 and pt[t] > 0 and ph[t] > 0:
                if by_shares:
                    qt, qh = want * ush, -want * hsh
                else:
                    qt = want * max(1.0, np.round(unit / pt[t]))
                    hb = abs(beta[t]) if (by_beta and beta[t] == beta[t]) else 1.0
                    qh = -want * max(1.0, np.round(hb * unit / ph[t]))
                c = _cost(qt, pt[t], bps, cps, cmin) + _cost(qh, ph[t], bps, cps, cmin)
                pnl[t] -= c
                trade_pnl = -c
                if ntr < trades.shape[0]:
                    trades[ntr, 0], trades[ntr, 2], trades[ntr, 3], trades[ntr, 4] = t, want, qt, qh
                    ntr += 1
            cur = want
        elif cur != 0 and band > 0 and not by_shares and pt[t] > 0 and ph[t] > 0:
            # keep the pair at its target $ size: resize a leg only when it drifts beyond the band
            tq = cur * unit / pt[t]
            hb = abs(beta[t]) if (by_beta and beta[t] == beta[t]) else 1.0
            th = -cur * hb * unit / ph[t]
            if abs(qt - tq) > band * abs(tq):
                nq = cur * max(1.0, np.round(abs(tq)))
                c = _cost(nq - qt, pt[t], bps, cps, cmin)
                pnl[t] -= c
                trade_pnl -= c
                qt = nq
            if abs(qh - th) > band * abs(th):
                nh = -cur * max(1.0, np.round(abs(th)))
                c = _cost(nh - qh, ph[t], bps, cps, cmin)
                pnl[t] -= c
                trade_pnl -= c
                qh = nh
        qt_a[t], qh_a[t] = qt, qh
    if cur != 0 and ntr > 0:
        trades[ntr - 1, 5] = trade_pnl              # open trade: mark-to-market so far
    return pnl, qt_a, qh_a, trades


@njit(cache=True)
def _cost(q, p, bps, cps, cmin):
    if q == 0:
        return 0.0
    c = abs(q) * p * bps / 1e4
    if cps > 0:
        c += max(abs(q) * cps, cmin)
    return c


# ---------------------------------------------------------------- portfolio + stats
def sharpe(pnl: pd.Series, bpy: int = 252) -> float:
    x = pnl.dropna()
    sd = x.std()
    return float(x.mean() / sd * math.sqrt(bpy)) if len(x) > 20 and sd > 0 else float("nan")


def summary(pnl: pd.Series, capital: float = 100_000.0, bpy: int = 252, trades: int | None = None) -> dict:
    x = pnl.fillna(0.0)
    eq = capital + x.cumsum()
    yearly = x.groupby(x.index.year).sum()
    out = {"pnl": float(x.sum()), "sharpe": sharpe(x, bpy), "max_dd_usd": float((eq - eq.cummax()).min()),
           "max_dd_pct": float((eq / eq.cummax() - 1).min()), "ann_pnl": float(x.mean() * bpy),
           "losing_years": int((yearly < 0).sum()), "years": int(len(yearly)),
           "yearly": {int(k): round(float(v), 2) for k, v in yearly.items()}}
    if trades is not None:
        out["trades"] = int(trades)
    return out


def trend_mask(q: pd.Series, n: int = 200, index=None) -> pd.Series:
    """True when QQQ closes above its n-day moving average. Computed on QQQ's own trading days
    (the shared close panel has NaN rows on non-US holidays, which would poison a plain rolling
    mean), then forward-filled onto `index`. Uses closes up to and including t, which is known at
    the close where the signal is decided; fills happen at the next close."""
    qq = q.dropna()
    up = (qq > qq.rolling(n).mean()).where(qq.rolling(n).count() >= n)
    up = up.reindex(index if index is not None else q.index).ffill()
    return up.fillna(False).astype(bool)


def rolling_gate_mask(pnl: pd.DataFrame, gate: float = 0.3, min_years: float = 3.0,
                      freq: str = "YS") -> pd.DataFrame:
    """Boolean frame: may ticker open trades on day t? Re-decided at each period start from the
    ticker's own rule P&L strictly before that date (trailing Sharpe >= gate, >= min_years active)."""
    starts = pd.date_range(pnl.index[0], pnl.index[-1] + pd.offsets.YearBegin(1), freq=freq)
    active = pnl.ne(0).astype(float).cumsum()
    csum, csq, cnt = pnl.fillna(0).cumsum(), (pnl.fillna(0) ** 2).cumsum(), pnl.notna().cumsum()
    mask = pd.DataFrame(False, index=pnl.index, columns=pnl.columns)
    for s0, s1 in zip(starts[:-1], starts[1:]):
        prev = pnl.index[pnl.index < s0]
        if not len(prev):
            continue
        p = prev[-1]
        n = cnt.loc[p]
        mu = csum.loc[p] / n
        var = (csq.loc[p] - n * mu * mu) / (n - 1)
        sh = mu / np.sqrt(var.where(var > 0)) * math.sqrt(252)
        ok = (sh >= gate) & (active.loc[p] > 252 * min_years)
        rows = (pnl.index >= s0) & (pnl.index < s1)
        mask.loc[rows, :] = np.broadcast_to(ok.to_numpy(), (rows.sum(), len(ok)))
    return mask


def entry_filters(sig: pd.DataFrame, rules: Rules) -> np.ndarray:
    """Statistical entry filters; every column was computed from bars before t only."""
    ok = np.ones(len(sig), dtype=np.bool_)
    need = (("max_half_life", "half_life"), ("adf_max", "adf"), ("max_hurst", "hurst"))
    for f, col in need:
        v = getattr(rules, f)
        if v and col not in sig:
            raise ValueError(f"rule {f} needs column '{col}': call add_diagnostics() first")
    if rules.max_half_life:
        h = sig["half_life"].to_numpy(float)
        ok &= (h > 0) & (h <= rules.max_half_life)
    if rules.adf_max:
        ok &= sig["adf"].to_numpy(float) < rules.adf_max
    if rules.max_hurst:
        ok &= sig["hurst"].to_numpy(float) < rules.max_hurst
    return ok


# ---------------------------------------------------------------- statistical diagnostics
def _ar1(sv: np.ndarray):
    """dS = mu + lam*S(-1): returns (half-life in bars, ADF t-stat of lam)."""
    y, x = np.diff(sv), sv[:-1]
    X = np.column_stack([np.ones(len(x)), x])
    coef, res, *_ = np.linalg.lstsq(X, y, rcond=None)
    lam = coef[1]
    resid = y - X @ coef
    s2 = resid @ resid / max(len(y) - 2, 1)
    cov = s2 * np.linalg.pinv(X.T @ X)
    t = lam / math.sqrt(cov[1, 1]) if cov[1, 1] > 0 else float("nan")
    hl = -math.log(2) / math.log1p(lam) if -1 < lam < 0 else float("inf")
    return hl, t


def hurst(sv: np.ndarray, lags=range(2, 21)) -> float:
    """Hurst exponent from the scaling of lagged differences: < 0.5 mean-reverting, > 0.5 trending."""
    lg = [l for l in lags if l < len(sv) // 2]
    tau = [np.std(sv[l:] - sv[:-l]) for l in lg]
    if len(lg) < 3 or min(tau) <= 0:
        return float("nan")
    return float(np.polyfit(np.log(lg), np.log(tau), 1)[0])


def add_diagnostics(sig: pd.DataFrame, window: int = 252, every: int = 21) -> pd.DataFrame:
    """Add half_life, adf (Engle-Granger step-2 ADF t-stat on the in-window OLS residual) and hurst,
    re-estimated every `every` bars from the `window` bars BEFORE that bar, then held constant."""
    out = sig.copy()
    lt, lh = np.log(sig.px.to_numpy(float)), np.log(sig.hpx.to_numpy(float))
    n = len(sig)
    hl = np.full(n, np.nan); adf = np.full(n, np.nan); hu = np.full(n, np.nan)
    for i in range(window, n, every):
        y, x = lt[i - window:i], lh[i - window:i]
        X = np.column_stack([np.ones(window), x])
        coef, *_ = np.linalg.lstsq(X, y, rcond=None)
        res = y - X @ coef
        h, t = _ar1(res)
        sl = slice(i, min(i + every, n))
        hl[sl], adf[sl], hu[sl] = h, t, hurst(res)
    out["half_life"], out["adf"], out["hurst"] = hl, adf, hu
    return out


EG_CRIT_5PCT = -3.37    # MacKinnon (2010) Engle-Granger, 2 variables, constant, ~250 obs


def ou_sscore(target: pd.Series, hedge: pd.Series, window: int = 60) -> pd.DataFrame:
    """Avellaneda & Lee (2010) s-score, strictly causal: on each bar t, regress the stock's daily
    returns on the hedge's over the previous `window` bars, cumulate the residuals into X, fit
    X(k+1) = a + b X(k) + e (OU), and score today's X(t) = X(t-1) + today's residual:
        s = (X(t) - m) / sigma_eq,  m = a/(1-b),  sigma_eq = sqrt(var(e)/(1-b^2)),  kappa = -ln(b)*252.
    Columns: z (= s), beta, half_life (bars), kappa, px, hpx."""
    df = pd.concat([target, hedge], axis=1, keys=["t", "h"]).dropna()
    df = df[(df.t > 0) & (df.h > 0)]
    rt, rh = np.log(df.t).diff().to_numpy(), np.log(df.h).diff().to_numpy()
    z, beta, hl, kap = _ou_kernel(rt, rh, window)
    return pd.DataFrame({"z": z, "beta": beta, "half_life": hl, "kappa": kap,
                         "px": df.t, "hpx": df.h}, index=df.index)


@njit(cache=True)
def _ou_kernel(rt, rh, w):
    n = len(rt)
    z = np.full(n, np.nan); beta = np.full(n, np.nan); hl = np.full(n, np.nan); kap = np.full(n, np.nan)
    for t in range(w + 1, n):
        y = rt[t - w:t]; x = rh[t - w:t]
        mx, my = x.mean(), y.mean()
        vx = ((x - mx) ** 2).sum()
        if vx <= 0:
            continue
        b = ((x - mx) * (y - my)).sum() / vx
        a0 = my - b * mx
        eps = y - a0 - b * x
        X = np.cumsum(eps)
        x0, x1 = X[:-1], X[1:]
        m0, m1 = x0.mean(), x1.mean()
        v0 = ((x0 - m0) ** 2).sum()
        if v0 <= 0:
            continue
        bb = ((x0 - m0) * (x1 - m1)).sum() / v0
        aa = m1 - bb * m0
        if not (0 < bb < 1):
            continue
        ze = x1 - aa - bb * x0
        var = (ze ** 2).sum() / (len(ze) - 2)
        seq = math.sqrt(var / (1 - bb * bb))
        m = aa / (1 - bb)
        xt = X[-1] + (rt[t] - a0 - b * rh[t])       # today's residual with yesterday's fit
        z[t] = (xt - m) / seq
        beta[t] = b
        k = -math.log(bb) * 252
        kap[t] = k
        hl[t] = math.log(2) / k * 252
    return z, beta, hl, kap


def cap_open_pairs(signals: dict, cap: int, priority: Optional[dict] = None) -> dict:
    """Portfolio limit: at most `cap` pairs open at once. Entries are taken first-come (ties broken
    by larger |z| when `priority` z-series are given); a blocked entry stays flat until its own
    signal resets to flat, so it never enters late in the middle of a move."""
    if not cap:
        return signals
    idx = sorted(set().union(*[s.index for s in signals.values()]))
    idx = pd.DatetimeIndex(idx)
    D = pd.DataFrame({t: s for t, s in signals.items()}).reindex(idx).fillna(0.0)
    Z = pd.DataFrame(priority).reindex(idx).abs().fillna(0.0) if priority else None
    raw = D.to_numpy()
    out = np.zeros_like(raw)
    blocked = np.zeros(raw.shape[1], dtype=bool)
    cols = list(D.columns)
    for i in range(len(idx)):
        prev = out[i - 1] if i else np.zeros(raw.shape[1])
        row = raw[i]
        keep = (prev != 0) & (row == prev)
        out[i, keep] = row[keep]
        blocked &= row != 0
        n_open = int(keep.sum())
        cand = [j for j in range(len(cols)) if row[j] != 0 and not keep[j] and not blocked[j]]
        if Z is not None:
            cand.sort(key=lambda j: -Z.iat[i, j])
        for j in cand:
            if n_open < cap:
                out[i, j] = row[j]
                n_open += 1
            else:
                blocked[j] = True
    return {t: pd.Series(out[:, k], idx).reindex(signals[t].index) for k, t in enumerate(cols)}
