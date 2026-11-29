"""beta_capture: the default live strategy (risk-on / risk-off beta trade vs QQQ).

Idea (the user's spec): when QQQ is trending UP and bonds (TLT/IEF) are trending DOWN (risk-on),
go LONG the highest-upside-beta stocks and SHORT QQQ at the same time (1 share : 1 share by
default). A stock with beta 3-5 rises 3-5x QQQ's move, so the long leg out-earns the QQQ short.
When QQQ trends DOWN and bonds trend UP (risk-off) do the mirror trade: SHORT the names that fall
hardest on down moves (highest downside beta) and go LONG QQQ. Exit as soon as the regime stops
matching, or on a per-trade stop / trailing stop / residual-z breakdown.

Honest caveat: 1 share stock : 1 share QQQ is NOT market-neutral. In risk-on it is net LONG the
market by roughly (beta*P_stock - P_qqq) QQQ-dollars per pair, in risk-off net SHORT. That
directional exposure is the point of the trade, and also its risk.

Everything here is causal: the regime, betas and z at bar t use closes up to and including t,
and positions decided at t earn the move from t to t+1 (costs charged at t).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

try:
    from numba import njit
except Exception:  # pragma: no cover
    def njit(*a, **k):
        def deco(f):
            return f
        return deco(a[0]) if a and callable(a[0]) else deco

REASONS = {1: "regime", 2: "stop", 3: "trail", 4: "z_break", 5: "end"}
SIZING = {"shares": 0, "notional": 1, "beta": 2, "shares_scaled": 3}
SHARE_MODES = ("shares", "shares_scaled")


@dataclass
class BCParams:
    fast: int = 5                 # EMA fast span (bars)
    slow: int = 21                # EMA slow span (bars)
    thr: float = 0.001            # min |fast/slow - 1| to call a trend (noise floor)
    confirm: int = 2              # bars a new trend must persist (fast confirmation / hysteresis)
    bond_filter: bool = True      # require bonds trending the opposite way
    bond_fast: int | None = None  # defaults to fast/slow/thr
    bond_slow: int | None = None
    bond_thr: float | None = None
    reverse: bool = True          # risk-off: short high-downside-beta stock / long QQQ (DEFAULT ON)
    top_k: int = 5
    beta_win: int = 140           # bars for rolling up/down beta (60m: 140 = ~20 sessions)
    min_corr: float = 0.4
    min_capture: float = 1.0      # long side needs upside beta >= min_capture * downside beta
    beta_lo: float = 0.3
    beta_hi: float = 5.0
    stab: float = 0.0             # >0: drop names whose beta moved > stab (fraction) over win/2
    stop: float = 0.0             # per-trade stop, fraction of gross entry notional (0 = off)
    trail: float = 0.0            # trailing stop from the trade's peak P&L, fraction of gross
    z_win: int = 35               # residual-z window (bars)
    z_break: float = 0.0          # exit long if residual z < -z_break (short: > +z_break); 0 = off
    cool: int = 0                 # bars before a stopped name may be re-entered
    sizing: str = "shares"        # shares (1:1 count) | shares_scaled (1:1 count, QQQ leg ~= unit_notional)
                                  # | notional ($ per leg) | beta (hedge = beta*$)
    min_dollar_beta: float = 1.25  # share modes only: need beta*P_stock/P_qqq >= this, else 1:1 shares
                                   # would be net SHORT the market in risk-on (cheap stock vs QQQ)
    unit_shares: float = 1.0
    unit_notional: float = 10_000.0

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "BCParams":
        ok = {k: v for k, v in d.items() if k in BCParams.__dataclass_fields__}
        return BCParams(**ok)


# ---------------------------------------------------------------- regime
@njit(cache=True)
def _ema(x, span):
    a = 2.0 / (span + 1.0)
    out = np.empty(len(x))
    m = np.nan
    for i in range(len(x)):
        v = x[i]
        if v == v:
            m = v if m != m else a * v + (1 - a) * m
        out[i] = m
    return out


@njit(cache=True)
def _trend(x, fast, slow, thr, confirm):
    """+1 up / -1 down / 0 flat with a hysteresis band and a confirmation count.
    Raw call: gap > thr -> +1, gap < -thr -> -1, |gap| < thr/2 -> 0, otherwise keep the last call.
    The published state only switches after the raw call has held for `confirm` bars."""
    ef, es = _ema(x, fast), _ema(x, slow)
    n = len(x)
    out = np.zeros(n)
    raw, state, cand, cnt = 0, 0, 0, 0
    for i in range(n):
        if ef[i] != ef[i] or es[i] != es[i] or i < slow:
            out[i] = 0
            continue
        g = ef[i] / es[i] - 1.0
        if g > thr:
            raw = 1
        elif g < -thr:
            raw = -1
        elif abs(g) < thr * 0.5:
            raw = 0
        if raw != state:
            if raw == cand:
                cnt += 1
            else:
                cand, cnt = raw, 1
            if cnt >= confirm:
                state, cnt = raw, 0
        else:
            cand, cnt = state, 0
        out[i] = state
    return out


def trend_state(px: pd.Series, fast: int, slow: int, thr: float, confirm: int) -> pd.Series:
    x = px.astype(float).ffill().to_numpy()
    return pd.Series(_trend(x, int(fast), int(slow), float(thr), int(confirm)), index=px.index)


def regime(qqq: pd.Series, bond: pd.Series | None, p: BCParams) -> pd.DataFrame:
    """Columns: qqq (+1/0/-1), bond (+1/0/-1), side (+1 risk-on, -1 risk-off, 0 flat)."""
    qt = trend_state(qqq, p.fast, p.slow, p.thr, p.confirm)
    if bond is not None and p.bond_filter:
        bt = trend_state(bond, p.bond_fast or p.fast, p.bond_slow or p.slow,
                         p.thr if p.bond_thr is None else p.bond_thr, p.confirm)
    else:
        bt = pd.Series(0.0, index=qqq.index)
    on = (qt > 0) & ((bt < 0) if p.bond_filter and bond is not None else True)
    off = (qt < 0) & ((bt > 0) if p.bond_filter and bond is not None else True)
    side = on.astype(float) - (off.astype(float) if p.reverse else 0.0)
    return pd.DataFrame({"qqq": qt, "bond": bt, "side": side})


# ---------------------------------------------------------------- betas / selection
def capture_betas(px: pd.DataFrame, qqq: pd.Series, win: int) -> dict[str, pd.DataFrame]:
    """Rolling beta, upside beta, downside beta and correlation of each column's bar returns vs
    QQQ's, over `win` bars, using returns up to and including t. Up/down betas are regressions
    through the origin on bars where QQQ rose / fell (standard up/down-capture betas)."""
    r = px.pct_change(fill_method=None)
    q = qqq.pct_change(fill_method=None)
    qv = q.to_numpy()[:, None]
    R = r.to_numpy()
    valid = ~np.isnan(R) & ~np.isnan(qv)
    Rz = np.where(valid, R, 0.0)
    Qz = np.where(valid, qv, 0.0)
    up = Qz > 0
    dn = Qz < 0
    mp = max(10, win // 3)

    def roll(a):
        return pd.DataFrame(a, index=px.index, columns=px.columns).rolling(win, min_periods=mp).sum()

    sxy, sxx = roll(Rz * Qz), roll(Qz * Qz)
    sxy_u, sxx_u = roll(np.where(up, Rz * Qz, 0.0)), roll(np.where(up, Qz * Qz, 0.0))
    sxy_d, sxx_d = roll(np.where(dn, Rz * Qz, 0.0)), roll(np.where(dn, Qz * Qz, 0.0))
    syy, cnt = roll(Rz * Rz), roll(valid.astype(float))
    sx, sy = roll(Qz), roll(Rz)
    beta = sxy / sxx.where(sxx > 0)
    bu = sxy_u / sxx_u.where(sxx_u > 0)
    bd = sxy_d / sxx_d.where(sxx_d > 0)
    cov = sxy - sx * sy / cnt
    vx, vy = sxx - sx * sx / cnt, syy - sy * sy / cnt
    corr = cov / np.sqrt((vx * vy).where((vx > 0) & (vy > 0)))
    corr = corr.where(cnt >= mp)
    return {"beta": beta.where(cnt >= mp), "beta_up": bu.where(cnt >= mp),
            "beta_dn": bd.where(cnt >= mp), "corr": corr}


def scores(b: dict[str, pd.DataFrame], p: BCParams) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Long-side score = upside beta (eligible: corr, band, up >= capture*down, stability);
    short-side score = downside beta (eligible: corr, band, stability)."""
    beta, bu, bd, corr = b["beta"], b["beta_up"], b["beta_dn"], b["corr"]
    ok = (corr >= p.min_corr) & (beta >= p.beta_lo) & (beta <= p.beta_hi)
    if p.stab > 0:
        lag = beta.shift(max(1, p.beta_win // 2))
        ok &= ((beta - lag).abs() / beta.abs()) <= p.stab
    longs = bu.where(ok & (bu >= p.min_capture * bd) & (bu > 0))
    shorts = bd.where(ok & (bd > 0))
    return longs, shorts


def residual_z(px: pd.DataFrame, qqq: pd.Series, beta: pd.DataFrame, win: int) -> pd.DataFrame:
    """z of the stock's beta-adjusted excess return over the last `win` bars (beta from t-1).
    Negative = the stock has stopped out-performing what its beta implies."""
    r = px.pct_change(fill_method=None)
    q = qqq.pct_change(fill_method=None)
    res = r.sub(beta.shift(1).mul(q, axis=0))
    mp = max(5, win // 2)
    s = res.rolling(win, min_periods=mp).sum()
    sd = res.rolling(max(win * 4, 20), min_periods=mp).std()
    return s / (sd * math.sqrt(win))


def dollar_beta(px: pd.DataFrame, qqq: pd.Series, beta: pd.DataFrame) -> pd.DataFrame:
    """beta * P_stock / P_qqq: the QQQ-equivalent $ the 1-share stock leg carries per $ of the
    1-share QQQ leg. > 1 means a 1:1-share pair is net long the market (the user's intended
    risk-on tilt); < 1 means it is actually net short."""
    return beta.mul(1.0, axis=0) * px.div(qqq, axis=0)


# ---------------------------------------------------------------- simulator
@njit(cache=True)
def _sim(P, Q, side, sl, ss, zr, B, K, stop, trail, zbreak, cool, smode, unit_n, unit_s,
         cost_bps, fl_bar, fs_bar):
    n, m = P.shape
    pnl = np.zeros(n)
    fund_ls = np.zeros(n)   # funding on long-stock legs (negative = paid)
    fund_ss = np.zeros(n)   # funding on short-stock legs (positive = received)
    fund_q = np.zeros(n)    # funding on the QQQ legs
    gross = np.zeros(n)
    netq = np.zeros(n)      # net QQQ-equivalent $ exposure (beta * stock $ + QQQ $)
    pos = np.zeros(m)
    qs = np.zeros(m)
    qh = np.zeros(m)
    lastp = np.full(m, np.nan)
    tp = np.zeros(m)
    peak = np.zeros(m)
    g0 = np.zeros(m)
    et = np.zeros(m, dtype=np.int64)
    last_stop = np.full(m, -10 ** 9, dtype=np.int64)
    cap = 400000
    T = np.zeros((cap, 9))   # entry_t, exit_t, j, side, pnl, reason, qs, qh, net_q_exposure
    nt = 0
    c = cost_bps * 1e-4
    lastq = Q[0]
    for t in range(n):
        q = Q[t] if Q[t] == Q[t] else lastq
        for j in range(m):
            if P[t, j] == P[t, j]:
                pj = P[t, j]
            else:
                pj = lastp[j]
            if pos[j] != 0:
                d = qs[j] * (pj - lastp[j]) + qh[j] * (q - lastq)
                fs = qs[j] * pj
                f1 = -fs * fl_bar if fs > 0 else -fs * fs_bar
                fh = qh[j] * q
                f2 = -fh * fl_bar if fh > 0 else -fh * fs_bar
                if fs > 0:
                    fund_ls[t] += f1
                else:
                    fund_ss[t] += f1
                fund_q[t] += f2
                d += f1 + f2
                pnl[t] += d
                tp[j] += d
                if tp[j] > peak[j]:
                    peak[j] = tp[j]
            lastp[j] = pj
        lastq = q
        if t == n - 1:
            break
        s = side[t]
        # exits
        for j in range(m):
            if pos[j] == 0:
                continue
            reason = 0
            if pos[j] != s:
                reason = 1
            elif stop > 0 and tp[j] < -stop * g0[j]:
                reason = 2
            elif trail > 0 and peak[j] > 0 and peak[j] - tp[j] > trail * g0[j]:
                reason = 3
            elif zbreak > 0 and zr[t, j] == zr[t, j] and pos[j] * zr[t, j] < -zbreak:
                reason = 4
            if reason:
                cc = (abs(qs[j]) * lastp[j] + abs(qh[j]) * q) * c
                pnl[t] -= cc
                tp[j] -= cc
                if nt < cap:
                    bj = B[et[j], j] if B[et[j], j] == B[et[j], j] else 1.0
                    T[nt, 0] = et[j]; T[nt, 1] = t; T[nt, 2] = j; T[nt, 3] = pos[j]
                    T[nt, 4] = tp[j]; T[nt, 5] = reason; T[nt, 6] = qs[j]; T[nt, 7] = qh[j]
                    T[nt, 8] = 0.0
                    nt += 1
                if reason >= 2:
                    last_stop[j] = t
                pos[j] = 0; qs[j] = 0; qh[j] = 0
        # entries
        if s != 0:
            held = 0
            for j in range(m):
                if pos[j] != 0:
                    held += 1
            if held < K:
                sc = sl[t] if s > 0 else ss[t]
                order = np.argsort(-np.where(sc == sc, sc, -1e18))
                for jj in range(m):
                    if held >= K:
                        break
                    j = order[jj]
                    if sc[j] != sc[j] or pos[j] != 0 or P[t, j] != P[t, j]:
                        continue
                    if t - last_stop[j] <= cool:
                        continue
                    pj = P[t, j]
                    bj = B[t, j] if B[t, j] == B[t, j] else 1.0
                    if smode == 0:
                        a = unit_s; h = unit_s
                    elif smode == 1:
                        a = unit_n / pj; h = unit_n / q
                    elif smode == 2:
                        a = unit_n / pj; h = bj * unit_n / q
                    else:
                        a = unit_n / q; h = a
                    pos[j] = s; qs[j] = s * a; qh[j] = -s * h
                    g0[j] = a * pj + h * q
                    cc = g0[j] * c
                    pnl[t] -= cc
                    tp[j] = -cc
                    peak[j] = 0.0
                    et[j] = t
                    held += 1
                    if nt < cap:   # remember entry exposure on the open-record slot later
                        pass
        for j in range(m):
            if pos[j] != 0:
                bj = B[t, j] if B[t, j] == B[t, j] else 1.0
                gross[t] += abs(qs[j]) * lastp[j] + abs(qh[j]) * q
                netq[t] += bj * qs[j] * lastp[j] + qh[j] * q
    # close anything still open at the end (marked, no exit cost)
    for j in range(m):
        if pos[j] != 0 and nt < cap:
            T[nt, 0] = et[j]; T[nt, 1] = n - 1; T[nt, 2] = j; T[nt, 3] = pos[j]
            T[nt, 4] = tp[j]; T[nt, 5] = 5; T[nt, 6] = qs[j]; T[nt, 7] = qh[j]
            nt += 1
    return pnl, T[:nt], fund_ls, fund_ss, fund_q, gross, netq


@dataclass
class BCResult:
    pnl: pd.Series
    trades: pd.DataFrame
    funding: pd.DataFrame
    exposure: pd.DataFrame
    regime: pd.DataFrame
    params: dict = field(default_factory=dict)


class Prepared:
    """Pre-computed betas / scores / residual z for one price panel + beta window (reused across
    the regime-parameter grid)."""

    def __init__(self, px: pd.DataFrame, qqq: pd.Series, bond: pd.Series | None, beta_win: int,
                 z_win: int = 35):
        self.px, self.qqq, self.bond = px, qqq, bond
        self.beta_win, self.z_win = beta_win, z_win
        self.b = capture_betas(px, qqq, beta_win)
        self.z = residual_z(px, qqq, self.b["beta"], z_win)
        self._sc: dict = {}

    def score(self, p: BCParams):
        shares = p.sizing in SHARE_MODES and p.min_dollar_beta > 0
        key = (p.min_corr, p.min_capture, p.beta_lo, p.beta_hi, p.stab, shares and p.min_dollar_beta)
        if key not in self._sc:
            sl, ss = scores(self.b, p)
            if shares:
                ok = dollar_beta(self.px, self.qqq, self.b["beta"]) >= p.min_dollar_beta
                sl, ss = sl.where(ok), ss.where(ok)
            self._sc[key] = (sl, ss)
        return self._sc[key]


def run(prep: Prepared, p: BCParams, costs, bpy: int, side_override: pd.Series | None = None) -> BCResult:
    reg = regime(prep.qqq, prep.bond, p)
    side = reg["side"] if side_override is None else side_override.reindex(prep.px.index).fillna(0)
    sl, ss = prep.score(p)
    c_bps = costs.slippage_bps + costs.fee_bps
    pnl, T, fls, fss, fq, gross, netq = _sim(
        prep.px.to_numpy(float), prep.qqq.to_numpy(float), side.to_numpy(float),
        sl.to_numpy(float), ss.to_numpy(float), prep.z.to_numpy(float), prep.b["beta"].to_numpy(float),
        int(p.top_k), float(p.stop), float(p.trail), float(p.z_break), int(p.cool), SIZING[p.sizing],
        float(p.unit_notional), float(p.unit_shares), float(c_bps),
        costs.funding_long_annual / bpy, costs.funding_short_annual / bpy)
    idx = prep.px.index
    cols = list(prep.px.columns)
    tr = pd.DataFrame(T, columns=["et", "xt", "j", "side", "pnl", "reason", "qs", "qh", "nq"])
    if len(tr):
        tr["ticker"] = [cols[int(j)] for j in tr["j"]]
        tr["entry"] = idx[tr["et"].astype(int)]
        tr["exit"] = idx[tr["xt"].astype(int)]
        tr["reason"] = tr["reason"].astype(int).map(REASONS)
        tr["bars"] = tr["xt"] - tr["et"]
        et = tr["et"].astype(int).to_numpy()
        jj = tr["j"].astype(int).to_numpy()
        B = prep.b["beta"].to_numpy(float)
        P = prep.px.to_numpy(float)
        Qa = prep.qqq.to_numpy(float)
        bb = np.nan_to_num(B[et, jj], nan=1.0)
        tr["beta"] = bb
        tr["nq"] = bb * tr["qs"] * P[et, jj] + tr["qh"] * Qa[et]   # net QQQ-equiv $ at entry
        tr = tr.drop(columns=["j"])
    fund = pd.DataFrame({"long_stock": fls, "short_stock": fss, "qqq": fq}, index=idx)
    expo = pd.DataFrame({"gross": gross, "net_qqq": netq}, index=idx)
    return BCResult(pd.Series(pnl, index=idx), tr, fund, expo, reg, p.to_dict())


def stats(res: BCResult, bpy: int, capital: float = 100_000.0) -> dict:
    from .vector import summary
    pnl = res.pnl
    out = summary(pnl.groupby(pnl.index.date).sum().rename(index=pd.Timestamp), capital, 252,
                  trades=len(res.trades))
    tr = res.trades
    out["win_rate"] = float((tr["pnl"] > 0).mean()) if len(tr) else float("nan")
    out["avg_trade"] = float(tr["pnl"].mean()) if len(tr) else 0.0
    out["funding_long_stock"] = float(res.funding["long_stock"].sum())
    out["funding_short_stock"] = float(res.funding["short_stock"].sum())
    out["funding_qqq"] = float(res.funding["qqq"].sum())
    out["time_in_market"] = float((res.exposure["gross"] > 0).mean())
    held = res.exposure["gross"] > 0
    out["avg_net_qqq_exposure"] = float(res.exposure["net_qqq"][held].mean()) if held.any() else 0.0
    if len(tr):
        out["long_trades"] = int((tr["side"] > 0).sum())
        out["short_trades"] = int((tr["side"] < 0).sum())
        out["pnl_long_side"] = float(tr.loc[tr["side"] > 0, "pnl"].sum())
        out["pnl_short_side"] = float(tr.loc[tr["side"] < 0, "pnl"].sum())
        out["avg_net_qqq_per_trade"] = float(tr["nq"].abs().mean())
    return out


def monthly(pnl: pd.Series, year: int) -> dict:
    x = pnl[pnl.index.year == year] if hasattr(pnl.index, "year") else pnl
    m = x.groupby(x.index.month).sum()
    return {int(k): round(float(v), 2) for k, v in m.items()}
