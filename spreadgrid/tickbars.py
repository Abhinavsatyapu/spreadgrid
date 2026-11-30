"""Tick bars (100T / 1000T) and O(1) incremental signal state for the low-latency live path.

Clock: one bar = N trades of the QQQ perp (xyz:XYZ100), the most active market in the universe
(~50 trades/min). Every other instrument is sampled at its last trade price when the clock bar
closes, so all series share one tick clock (needed for betas). 100T ~= 2 min, 1000T ~= 20 min on
average, faster when the market is busy.

Historical bars: Hyperliquid has no public historical trade tape, so `bars_from_candles` rebuilds
them from candle trade counts (a bar closes on the first candle whose cumulative XYZ100 count
crosses the next multiple of N; a candle that crosses several multiples emits one bar). With 1m
candles (~49 trades each) 100T bars are close to exact; 1000T bars from 5m/15m candles too.
`bars_from_trades` builds exact bars from a recorded tape (research/record_trades.py).
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np
import pandas as pd


def bars_from_candles(df: pd.DataFrame, n: int, clock: str = "QQQ", factors: dict | None = None,
                      with_counts: bool = False):
    """Bars on the clock's trade count. with_counts=True also returns, per bar and ticker, the trade
    count of the closing candle (0 = the sampled price is a stale print from an earlier candle)."""
    cnt = df[f"{clock}__n"].fillna(0).astype(np.int64)
    cum = cnt.cumsum().to_numpy()
    k = cum // n
    close = np.r_[k[0] > 0, k[1:] > k[:-1]]
    px = df[[c for c in df.columns if not c.endswith("__n")]].ffill()
    if factors:
        px = px.mul(pd.Series({c: factors.get(c, 1.0) for c in px.columns}), axis=1)
    out = px[close].copy()
    out["_trades"] = np.diff(np.r_[0, cum[close]])
    if with_counts:
        nc = df[[c for c in df.columns if c.endswith("__n")]][close]
        nc.columns = [c[:-3] for c in nc.columns]
        return out, nc.fillna(0)
    return out


def bars_from_trades(tr: pd.DataFrame, n: int, clock_coin: str, coin_to_t: dict,
                     factors: dict | None = None) -> pd.DataFrame:
    """tr: columns time_ms, coin, px (raw tape). Exact N-trade bars on the clock coin."""
    tr = tr.sort_values(["time_ms"]).reset_index(drop=True)
    tr["t"] = tr["coin"].map(coin_to_t)
    tr = tr[tr["t"].notna()]
    clk = tr[tr["coin"] == clock_coin]
    ends = clk["time_ms"].to_numpy()[n - 1::n]
    if not len(ends):
        return pd.DataFrame()
    wide = tr.pivot_table(index="time_ms", columns="t", values="px", aggfunc="last").sort_index().ffill()
    out = wide.reindex(wide.index.union(ends)).ffill().loc[ends]
    out.index = pd.to_datetime(out.index, unit="ms", utc=True)
    if factors:
        out = out.mul(pd.Series({c: factors.get(c, 1.0) for c in out.columns}), axis=1)
    out["_trades"] = n
    return out


class BarTrend:
    """O(1) per bar; identical to beta_capture._trend (EMA gap, noise floor, hysteresis, confirm)."""

    def __init__(self, fast: int, slow: int, thr: float, confirm: int):
        self.fast, self.slow, self.thr, self.confirm = fast, slow, thr, confirm
        self.af, self.as_ = 2.0 / (fast + 1), 2.0 / (slow + 1)
        self.ef = self.es = math.nan
        self.i = -1
        self.raw = self.state = self.cand = self.cnt = 0
        self.gap = math.nan

    def update(self, x: float) -> int:
        self.i += 1
        if x == x:
            if self.ef != self.ef:
                self.ef = self.es = x
            else:
                self.ef = self.af * x + (1 - self.af) * self.ef
                self.es = self.as_ * x + (1 - self.as_) * self.es
        if self.ef != self.ef or self.i < self.slow:
            return 0
        g = self.ef / self.es - 1.0
        self.gap = g
        if g > self.thr:
            self.raw = 1
        elif g < -self.thr:
            self.raw = -1
        elif abs(g) < self.thr * 0.5:
            self.raw = 0
        if self.raw != self.state:
            if self.raw == self.cand:
                self.cnt += 1
            else:
                self.cand, self.cnt = self.raw, 1
            if self.cnt >= self.confirm:
                self.state, self.cnt = self.raw, 0
        else:
            self.cand, self.cnt = self.state, 0
        return self.state


class _Roll:
    """Running sum over the last w values of an (m,) vector: O(m) per push, no recompute."""

    def __init__(self, w: int, m: int):
        self.w, self.buf, self.s = w, deque(), np.zeros(m)

    def push(self, v: np.ndarray):
        self.buf.append(v)
        self.s += v
        if len(self.buf) > self.w:
            self.s -= self.buf.popleft()
        return self.s


class IncrementalBetas:
    """Rolling beta / upside beta / downside beta / corr of m names vs QQQ over `win` bars and the
    residual z over `z_win` bars, updated in O(m) per bar (same formulas as beta_capture.capture_betas
    and residual_z)."""

    def __init__(self, m: int, win: int, z_win: int):
        self.m, self.win, self.z_win = m, win, z_win
        self.mp = max(10, win // 3)
        names = ["xy", "xx", "xyu", "xxu", "xyd", "xxd", "yy", "cnt", "sx", "sy"]
        self.R = {k: _Roll(win, m) for k in names}
        self.zmp = max(5, z_win // 2)
        self.rs = _Roll(z_win, m)
        self.rs_cnt = _Roll(z_win, m)
        self.rsd = [_Roll(max(z_win * 4, 20), m) for _ in range(3)]   # count, sum, sumsq of residuals
        self.last_p = None
        self.last_q = None
        self.beta_prev = np.full(m, np.nan)
        self.out = {k: np.full(m, np.nan) for k in ("beta", "beta_up", "beta_dn", "corr", "z")}

    def update(self, p: np.ndarray, q: float):
        if self.last_p is None:
            self.last_p, self.last_q = p.copy(), q
            return self.out
        with np.errstate(invalid="ignore", divide="ignore"):
            r = p / self.last_p - 1.0
            rq = q / self.last_q - 1.0 if self.last_q else np.nan
        self.last_p, self.last_q = np.where(np.isfinite(p), p, self.last_p), q
        valid = np.isfinite(r) & np.isfinite(rq)
        rz = np.where(valid, r, 0.0)
        qz = np.where(valid, rq if np.isfinite(rq) else 0.0, 0.0)
        up, dn = qz > 0, qz < 0
        S = {k: self.R[k].push(v) for k, v in (
            ("xy", rz * qz), ("xx", qz * qz), ("xyu", np.where(up, rz * qz, 0)), ("xxu", np.where(up, qz * qz, 0)),
            ("xyd", np.where(dn, rz * qz, 0)), ("xxd", np.where(dn, qz * qz, 0)), ("yy", rz * rz),
            ("cnt", valid.astype(float)), ("sx", qz), ("sy", rz))}
        ok = S["cnt"] >= self.mp
        with np.errstate(invalid="ignore", divide="ignore"):
            beta = np.where(ok & (S["xx"] > 0), S["xy"] / S["xx"], np.nan)
            bu = np.where(ok & (S["xxu"] > 0), S["xyu"] / S["xxu"], np.nan)
            bd = np.where(ok & (S["xxd"] > 0), S["xyd"] / S["xxd"], np.nan)
            c = S["cnt"]
            cov = S["xy"] - S["sx"] * S["sy"] / c
            vx, vy = S["xx"] - S["sx"] ** 2 / c, S["yy"] - S["sy"] ** 2 / c
            corr = np.where(ok & (vx > 0) & (vy > 0), cov / np.sqrt(np.abs(vx * vy)), np.nan)
            res = r - self.beta_prev * rq                      # beta from t-1, like residual_z
            rv = np.isfinite(res)
            res0 = np.where(rv, res, 0.0)
            zs = self.rs.push(res0)
            zc = self.rs_cnt.push(rv.astype(float))
            n_, s1, s2 = (self.rsd[0].push(rv.astype(float)), self.rsd[1].push(res0), self.rsd[2].push(res0 * res0))
            var = (s2 - s1 * s1 / np.where(n_ > 0, n_, np.nan)) / np.where(n_ > 1, n_ - 1, np.nan)
            sd = np.sqrt(np.where(var > 0, var, np.nan))
            z = np.where((zc >= self.zmp) & (n_ >= self.zmp), zs / (sd * math.sqrt(self.z_win)), np.nan)
        self.beta_prev = beta
        self.out = {"beta": beta, "beta_up": bu, "beta_dn": bd, "corr": corr, "z": z}
        return self.out
