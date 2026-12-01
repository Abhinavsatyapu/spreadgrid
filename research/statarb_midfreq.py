"""Mid-frequency stat-arb vs the live hourly rule, same costs/funding, same universes (core17, core+scan).

Window: yfinance 5m/15m/30m only go back ~60 trading days (here 2026-09-08 .. 2026-11-30, last complete
session). Hyperliquid candleSnapshot caps at 5000 candles (~17d of 5m, ~52d of 15m, ~104d of 30m), so
the research uses the longer yfinance panel and compares the hourly live rule on THIS SAME window.
Scaled lookbacks keep the live rule's clock-time windows (L=70 hourly bars, Kalman W=140, bond 140).
Half-life for the time stop is the hourly 450-bar estimator (64 trading days; mid-freq history is too
short for a scaled 450-hour window), mapped onto mid-freq bars (tmax = tk * hl_hours * scale).
Fills are next bar (next 5m bar for the intrabar variants). Risk: max 8 open, $150 stop, paper only.
    -> results/statarb_midfreq.json, docs/statarb_midfreq.md
"""
from __future__ import annotations

import itertools
import json
import math
import multiprocessing as mp
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from numba import njit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import statarb_v2 as M  # noqa: E402
from edge_search import dsr_sr0, psr  # noqa: E402
from spreadgrid import statarb2 as S  # noqa: E402
from spreadgrid import statarb_scan as SC  # noqa: E402
import statarb_scan_bt as SB  # noqa: E402
import statarb_winrate as W  # noqa: E402

COST = dict(M.COST)          # taker 4.5 bp + slip 3 bp, fund_long 0.065, fund_short 0.03
GROSS = 1000.0
MAX_OPEN, USD_STOP = 8, 150.0
ANN = 252
WINDOW_END = pd.Timestamp("2026-11-30 20:30:00", tz="UTC")   # last complete 15:30 ET bar on 30 Nov
SCALE = {60: 1, 30: 2, 15: 4, 5: 12}
L0, W0, BOND0, HL_WIN0, HL_EVERY0 = 70, 140, 140, 450, 7
LIVE = dict(z_in=2.0, z_out=0.5, z_stop=4.0, tk=3.0, usd_stop=USD_STOP, entry=0)
ASTOP = dict(z_in=2.0, z_out=0.5, z_stop=5.0, tk=6.0, usd_stop=USD_STOP, entry=0)
# retune grid (clock-time L in hourly bars); stops are applied as a separate layer, not searched
RETUNE_L = (35, 70, 105, 140)
RETUNE_ZIN = (1.5, 2.0, 2.5)
RETUNE_ZOUT = (0.0, 0.5, 1.0)
PERSIST_N = (5, 15, 30)     # minutes
# DSR: prior published research trials + every mid-freq trial in this file
PRIOR_TRIALS = 35654        # win-rate study running total (34,620 + that study's candidates)


# --------------------------------------------------------------------------- data
def resample_session(px5: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Regular-session bars labeled at the bar open (9:30, then every `minutes` minutes ET), last 5m close."""
    x = px5.copy()
    x.index = x.index.tz_convert("America/New_York")
    mins = x.index.hour * 60 + x.index.minute - (9 * 60 + 30)
    x = x[mins >= 0]
    slot = (mins[mins >= 0] // minutes) * minutes + (9 * 60 + 30)
    # drop slots after the 15:30 bar (covers 15:30-16:00)
    keep = slot <= (15 * 60 + 30)
    x, slot = x[keep], slot[keep]
    lab = pd.to_datetime(x.index.date) + pd.to_timedelta(slot, unit="m")
    lab = lab.tz_localize("America/New_York", ambiguous="infer")
    r = x.groupby(lab).last()
    r.index = r.index.tz_convert("UTC")
    return r.sort_index()


def load_hourly() -> pd.DataFrame:
    """Long 60m research file, extended through WINDOW_END with 5m-resampled bars (overlap matches exactly)."""
    h = pd.read_csv(ROOT / "data/intraday/close_60m.csv.gz", index_col=0, parse_dates=True)
    if h.index.tz is None:
        h.index = h.index.tz_localize("UTC")
    p5 = pd.read_csv(ROOT / "data/intraday/close_5m.csv.gz", index_col=0, parse_dates=True)
    if p5.index.tz is None:
        p5.index = p5.index.tz_localize("UTC")
    r = resample_session(p5, 60)
    missing = r.index.difference(h.index)
    px = pd.concat([h, r.loc[missing]]).sort_index()
    px = px.loc[px.index <= WINDOW_END]
    # prefer columns present in both; keep QQQ/TLT
    return px


def load_px(minutes: int, hourly: pd.DataFrame) -> pd.DataFrame:
    if minutes == 60:
        return hourly
    src = ROOT / f"data/intraday/close_{minutes}m.csv.gz"
    src5 = ROOT / "data/intraday/close_5m.csv.gz"
    if src.exists():
        px = pd.read_csv(src, index_col=0, parse_dates=True)
        if px.index.tz is None:
            px.index = px.index.tz_localize("UTC")
    else:
        p5 = pd.read_csv(src5, index_col=0, parse_dates=True)
        if p5.index.tz is None:
            p5.index = p5.index.tz_localize("UTC")
        px = resample_session(p5, minutes)
    return px.loc[px.index <= WINDOW_END]


class P:
    """A price panel at one bar size, plus bond filter (window scaled to the same clock time as 140 hourly bars)."""

    def __init__(self, px: pd.DataFrame, minutes: int):
        px = px[px["QQQ"].notna()].copy()
        self.minutes, self.scale = minutes, 60 // minutes
        self.px, self.idx, self.n = px, px.index, len(px)
        self.ty = (self.idx - self.idx[0]).total_seconds().to_numpy() / (365.25 * 86400)
        self.day = pd.factorize(self.idx.tz_convert("America/New_York").normalize())[0]
        q = np.log(px.QQQ.astype(float))
        tlt = np.log(px.TLT.astype(float).ffill())
        w = BOND0 * self.scale
        bc = q.diff().rolling(w, min_periods=max(20, w // 2)).corr(tlt.diff()).to_numpy()
        self.bond = np.nan_to_num(bc, nan=0.0) < 0
        self.bond_raw = bc

    def leg(self, t):
        return self.px[t].astype(float).ffill().to_numpy()

    def daily(self, pnl, a=0, b=None):
        b = self.n if b is None else b
        if a >= b:
            return np.zeros(0)
        d = np.bincount(self.day[a:b] - self.day[a], weights=pnl[a:b], minlength=int(self.day[b - 1] - self.day[a] + 1))
        return d


def locate(idx, ts):
    return int(idx.searchsorted(ts))


# --------------------------------------------------------------------------- scanner (hourly, then mapped)
def build_scan_mask(H: P):
    """Active core+scan mask on the hourly panel, same scanner as research/statarb_winrate.py (SC.RULES)."""
    # Reuse Data() only for pair list / START_RULE helpers; scan on our extended hourly prices.
    orig = M.D
    # a thin stand-in so liquid_universe + START_RULE helpers can run
    class _D:
        pass
    d = _D()
    d.px, d.idx, d.n = H.px, H.idx, H.n
    d.ty, d.day = H.ty, H.day
    d.allow_bond, d.oos0 = H.bond, int(H.idx.searchsorted(pd.Timestamp("2024-07-01", tz="UTC")))
    d.pairs = [(t, "QQQ", "qqq") for t in M.QQQ_PAIRS if t in H.px] + [
        (a, b, s) for a, b, s in M.SECTOR_PAIRS if a in H.px and b in H.px]
    M.D = d
    try:
        syms, _ = SB.liquid_universe(H.px)
        # names that don't have enough hourly history drop out, as in the original study
        LP = {s: np.log(H.px[s].astype(float).ffill(limit=3).to_numpy()) for s in syms if s in H.px}
        SB._G.update(LP=LP, rules=SC.RULES)
        # scans from 900 bars before the mid-freq first date (or oos0) so hysteresis is warm
        t0 = max(d.oos0, SC.RULES["win"])
        times = list(range(t0, H.n, SB.EVERY))
        with mp.get_context("fork").Pool(7) as pool:
            scans = dict(pool.imap_unordered(SB._scan_job, times, chunksize=4))
        core = {f"{t}/QQQ" for t in M.QQQ_PAIRS if t in H.px}
        active, mask = {k: dict(a=k.split("/")[0], b="QQQ") for k in core}, {}
        for i, t in enumerate(times):
            t1 = times[i + 1] if i + 1 < len(times) else H.n
            lp = {s: LP[s][t - SC.RULES["win"]:t] for s in LP}
            active, _, _ = SC.update_active(active, scans[t], lp, core)
            for k in active:
                mask.setdefault(k, np.zeros(H.n, bool))[t:t1] = True
        for k in core:
            mask.setdefault(k, np.zeros(H.n, bool))[:] = True
        return mask, sorted(mask)
    finally:
        M.D = orig


def map_series(src_idx, src, dst_idx, default=np.nan):
    """Last src value at or before each dst timestamp (causal)."""
    j = src_idx.searchsorted(dst_idx, side="right") - 1
    out = np.full(len(dst_idx), default, dtype=np.asarray(src).dtype if not np.isscalar(src) else float)
    ok = j >= 0
    if np.isscalar(src):
        return out
    arr = np.asarray(src)
    if arr.ndim == 1:
        out[ok] = arr[j[ok]]
    return out


def map_mask(src_idx, mask: np.ndarray, dst_idx):
    j = src_idx.searchsorted(dst_idx, side="right") - 1
    out = np.zeros(len(dst_idx), dtype=bool)
    ok = j >= 0
    out[ok] = mask[j[ok]]
    return out


# --------------------------------------------------------------------------- signals
def pair_signal(panel: P, a, b, L, W, hl_hourly=None, h_idx=None):
    A, B = panel.leg(a), panel.leg(b)
    x, y = np.log(A), np.log(B)
    beta = S.BETA_FN["ret_kalman"](x, y, W)
    z = S.zscore(x, y, beta, L)
    if hl_hourly is not None:
        hl = map_series(h_idx, hl_hourly, panel.idx)
    else:
        hl = S.rolling_half_life(x, y, beta, win=min(HL_WIN0 * panel.scale, max(50, panel.n // 3)),
                                 every=max(1, HL_EVERY0 * panel.scale))
    mode = "shares" if b == "QQQ" else "dollar"
    qa, qb = S.shares_for(mode, A, B, beta, GROSS)
    valid = np.isfinite(A) & np.isfinite(B) & np.isfinite(panel.px[a].to_numpy(float)) & np.isfinite(z)
    return dict(A=A, B=B, Z=z, beta=beta, hl=hl, qa=qa, qb=qb, valid=valid)


def hourly_hl(H: P, a, b):
    A, B = H.leg(a), H.leg(b)
    x, y = np.log(A), np.log(B)
    beta = S.BETA_FN["ret_kalman"](x, y, W0)
    return S.rolling_half_life(x, y, beta, win=HL_WIN0, every=HL_EVERY0)


def pack(rows):
    keys = list(rows)
    U = {k: np.ascontiguousarray(np.column_stack([rows[p][k] for p in keys]))
         for k in ("A", "B", "Z", "qa", "qb", "hl")}
    U["valid"] = np.column_stack([rows[p]["valid"] for p in keys])
    return U, keys


def build_universe(panel: P, keys, scan_hmask, H: P, L, W, hl_cache):
    rows = {}
    for k in keys:
        a, b = k.split("/")
        if a not in panel.px.columns or b not in panel.px.columns:
            continue
        if k not in hl_cache:
            hl_cache[k] = hourly_hl(H, a, b)
        rows[k] = pair_signal(panel, a, b, L, W, hl_cache[k], H.idx)
        al = rows[k]["valid"] & panel.bond
        if scan_hmask is not None and k in scan_hmask:
            al = al & map_mask(H.idx, scan_hmask[k], panel.idx)
        elif scan_hmask is not None:
            al = al & False
        rows[k]["al"] = al
    U, keys = pack(rows)
    U["al"] = np.column_stack([rows[k]["al"] for k in keys])
    return U, keys


# --------------------------------------------------------------------------- simulator (fees recorded)
@njit(cache=True)
def sim(A, B, Z, allow, tmax, QA, QB, ty, start, end, z_in, z_out, z_stop, cost, f_long, f_short,
        usd_stop, max_open):
    n, K = A.shape
    pnl = np.zeros((n, K))
    fee = np.zeros((n, K))
    tr = np.zeros((n * K // 2 + 4, 8))
    nt = 0
    side = np.zeros(K); qa = np.zeros(K); qb = np.zeros(K)
    t_in = np.zeros(K, np.int64); tm = np.zeros(K, np.int64); acc = np.zeros(K); ze = np.zeros(K)
    fees = np.zeros(K)
    pend = np.zeros(K, np.int64); pend_t = np.zeros(K, np.int64); pend_r = np.zeros(K, np.int64)
    cool = np.zeros(K, np.bool_)
    for t in range(max(start, 1), end):
        last = t == end - 1
        nopen = 0
        for k in range(K):
            if side[k] != 0:
                dts = ty[t] - ty[t - 1]
                g = qa[k] * (A[t, k] - A[t - 1, k]) - (f_long if qa[k] > 0 else -f_short) * abs(qa[k]) * A[t - 1, k] * dts
                g += qb[k] * (B[t, k] - B[t - 1, k]) - (f_long if qb[k] > 0 else -f_short) * abs(qb[k]) * B[t - 1, k] * dts
                pnl[t, k] += g; acc[k] += g
            if pend[k] != 0 and t >= pend_t[k] + 1:
                if pend[k] == 9:
                    c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                    pnl[t, k] -= c; acc[k] -= c; fee[t, k] += c; fees[k] += c
                    tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]
                    tr[nt, 4] = pend_r[k]; tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 7] = fees[k]; nt += 1
                    side[k] = 0; qa[k] = 0; qb[k] = 0; fees[k] = 0
                elif side[k] == 0 and not last:
                    s = pend[k]
                    qa[k] = s * QA[t, k]; qb[k] = -s * QB[t, k]
                    if np.isfinite(qa[k]) and np.isfinite(qb[k]) and qa[k] != 0:
                        side[k] = s; t_in[k] = t; tm[k] = tmax[t, k]
                        c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                        acc[k] = -c; pnl[t, k] -= c; fee[t, k] += c; fees[k] = c
                    else:
                        qa[k] = 0; qb[k] = 0
                pend[k] = 0
            if last and side[k] != 0:
                c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                pnl[t, k] -= c; acc[k] -= c; fee[t, k] += c; fees[k] += c
                tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]
                tr[nt, 4] = 4; tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 7] = fees[k]; nt += 1
                side[k] = 0
            if side[k] != 0 or (pend[k] != 0 and pend[k] < 8):
                nopen += 1
        if last:
            break
        # exits
        for k in range(K):
            zt = Z[t, k]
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
        # entries by |z|
        order = np.arange(K)
        for i in range(1, K):
            j = i
            while j > 0:
                za, zb = Z[t, order[j]], Z[t, order[j - 1]]
                va = abs(za) if np.isfinite(za) else -1.0
                vb = abs(zb) if np.isfinite(zb) else -1.0
                if va > vb:
                    tmp = order[j]; order[j] = order[j - 1]; order[j - 1] = tmp; j -= 1
                else:
                    break
        for i in range(K):
            k = order[i]
            zt = Z[t, k]
            if not np.isfinite(zt) or side[k] != 0 or pend[k] != 0:
                continue
            want = 1 if zt <= -z_in else (-1 if zt >= z_in else 0)
            if want == 0 or cool[k] or not allow[t, k]:
                continue
            if max_open > 0 and nopen >= max_open:
                continue
            pend[k] = want; pend_t[k] = t; ze[k] = zt
            nopen += 1
    return pnl, fee, tr[:nt]


@njit(cache=True)
def sim_persist(A, B, Z, allow, tmax, QA, QB, ty, start, end, z_in, z_out, z_stop, cost, f_long, f_short,
                usd_stop, max_open, persist):
    """Same as sim, but an entry (or z_out exit) must hold for `persist` consecutive bars before it is armed.
    z-stop and $ stop fire immediately (risk). persist==1 is identical to sim."""
    n, K = A.shape
    pnl = np.zeros((n, K)); fee = np.zeros((n, K))
    tr = np.zeros((n * K // 2 + 4, 8)); nt = 0
    side = np.zeros(K); qa = np.zeros(K); qb = np.zeros(K)
    t_in = np.zeros(K, np.int64); tm = np.zeros(K, np.int64); acc = np.zeros(K); ze = np.zeros(K)
    fees = np.zeros(K)
    pend = np.zeros(K, np.int64); pend_t = np.zeros(K, np.int64); pend_r = np.zeros(K, np.int64)
    cool = np.zeros(K, np.bool_)
    hold = np.zeros(K, np.int64)          # consecutive bars the pending intent has been true
    intent = np.zeros(K, np.int64)        # +1 long entry, -1 short entry, 9 exit
    for t in range(max(start, 1), end):
        last = t == end - 1
        nopen = 0
        for k in range(K):
            if side[k] != 0:
                dts = ty[t] - ty[t - 1]
                g = qa[k] * (A[t, k] - A[t - 1, k]) - (f_long if qa[k] > 0 else -f_short) * abs(qa[k]) * A[t - 1, k] * dts
                g += qb[k] * (B[t, k] - B[t - 1, k]) - (f_long if qb[k] > 0 else -f_short) * abs(qb[k]) * B[t - 1, k] * dts
                pnl[t, k] += g; acc[k] += g
            if pend[k] != 0 and t >= pend_t[k] + 1:
                if pend[k] == 9:
                    c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                    pnl[t, k] -= c; acc[k] -= c; fee[t, k] += c; fees[k] += c
                    tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]
                    tr[nt, 4] = pend_r[k]; tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 7] = fees[k]; nt += 1
                    side[k] = 0; qa[k] = 0; qb[k] = 0; fees[k] = 0
                elif side[k] == 0 and not last:
                    s = pend[k]
                    qa[k] = s * QA[t, k]; qb[k] = -s * QB[t, k]
                    if np.isfinite(qa[k]) and np.isfinite(qb[k]) and qa[k] != 0:
                        side[k] = s; t_in[k] = t; tm[k] = tmax[t, k]
                        c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                        acc[k] = -c; pnl[t, k] -= c; fee[t, k] += c; fees[k] = c
                    else:
                        qa[k] = 0; qb[k] = 0
                pend[k] = 0
            if last and side[k] != 0:
                c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                pnl[t, k] -= c; acc[k] -= c; fee[t, k] += c; fees[k] += c
                tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]
                tr[nt, 4] = 4; tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 7] = fees[k]; nt += 1
                side[k] = 0
            if side[k] != 0 or (pend[k] != 0 and pend[k] < 8):
                nopen += 1
        if last:
            break
        for k in range(K):
            zt = Z[t, k]
            if cool[k] and np.isfinite(zt) and abs(zt) < z_in:
                cool[k] = False
            if side[k] != 0 and pend[k] == 0 and np.isfinite(zt):
                r = 0
                if z_stop > 0 and abs(zt) >= z_stop:
                    r = 2
                elif usd_stop > 0 and acc[k] <= -usd_stop:
                    r = 5
                elif tm[k] > 0 and t - t_in[k] >= tm[k]:
                    r = 3
                elif (side[k] == 1 and zt >= -z_out) or (side[k] == -1 and zt <= z_out):
                    r = 1
                if r in (2, 5, 3):
                    pend[k] = 9; pend_t[k] = t; pend_r[k] = r; intent[k] = 0; hold[k] = 0
                    if r in (2, 5):
                        cool[k] = True
                elif r == 1:
                    if intent[k] == 9:
                        hold[k] += 1
                    else:
                        intent[k] = 9; hold[k] = 1
                    if hold[k] >= persist:
                        pend[k] = 9; pend_t[k] = t; pend_r[k] = 1; intent[k] = 0; hold[k] = 0
                else:
                    if intent[k] == 9:
                        intent[k] = 0; hold[k] = 0
        order = np.arange(K)
        for i in range(1, K):
            j = i
            while j > 0:
                za, zb = Z[t, order[j]], Z[t, order[j - 1]]
                va = abs(za) if np.isfinite(za) else -1.0
                vb = abs(zb) if np.isfinite(zb) else -1.0
                if va > vb:
                    tmp = order[j]; order[j] = order[j - 1]; order[j - 1] = tmp; j -= 1
                else:
                    break
        for i in range(K):
            k = order[i]
            zt = Z[t, k]
            if not np.isfinite(zt) or side[k] != 0 or pend[k] != 0:
                if intent[k] in (1, -1) and (side[k] != 0 or pend[k] != 0):
                    intent[k] = 0; hold[k] = 0
                continue
            want = 1 if zt <= -z_in else (-1 if zt >= z_in else 0)
            if want == 0 or cool[k] or not allow[t, k]:
                if intent[k] in (1, -1):
                    intent[k] = 0; hold[k] = 0
                continue
            if intent[k] == want:
                hold[k] += 1
            else:
                intent[k] = want; hold[k] = 1
            if hold[k] < persist:
                continue
            if max_open > 0 and nopen >= max_open:
                continue
            pend[k] = want; pend_t[k] = t; ze[k] = zt; intent[k] = 0; hold[k] = 0
            nopen += 1
    return pnl, fee, tr[:nt]


TC = ["entry", "exit", "side", "pnl", "reason", "bars", "z_entry", "fees"]


def run(U, panel: P, cfg, start, end=None, persist=1):
    end = panel.n if end is None else end
    tm = S.tmax_from_hl(U["hl"], cfg["tk"], cfg.get("L", L0 * panel.scale))
    co = COST
    args = (U["A"], U["B"], U["Z"], np.ascontiguousarray(U["al"]), tm, U["qa"], U["qb"], panel.ty,
            start - 1, end, cfg["z_in"], cfg["z_out"], cfg["z_stop"],
            (co["taker_bps"] + co["slip_bps"]) * 1e-4, co["fund_long"], co["fund_short"],
            cfg["usd_stop"], MAX_OPEN)
    if persist <= 1:
        pnl, fee, tr = sim(*args)
    else:
        pnl, fee, tr = sim_persist(*args, persist)
    return pnl.sum(1), fee.sum(1), pd.DataFrame(tr, columns=TC)


def tstats(panel: P, p, fee, T, a, b, sr0=None):
    T = T[(T.entry >= a) & (T.entry < b)].copy()
    d = panel.daily(p, a, b)
    # drop empty days with no session bars
    used = np.unique(panel.day[a:b] - panel.day[a]) if b > a else np.zeros(0, int)
    d = d[used] if len(used) else d
    sr = float(d.mean() / d.std()) if len(d) > 1 and d.std() > 0 else 0.0
    w, l = T.pnl[T.pnl > 0], T.pnl[T.pnl <= 0]
    n = len(T)
    out = dict(trades=int(n), win_pct=round(100 * len(w) / n, 1) if n else 0.0,
               net=round(float(p[a:b].sum()), 2),
               max_dd=round(S.max_drawdown(p[a:b]), 2),
               pf=round(float(w.sum() / -l.sum()), 2) if len(l) and l.sum() < 0 else None,
               avg_win=round(float(w.mean()), 2) if len(w) else 0.0,
               avg_loss=round(float(l.mean()), 2) if len(l) else 0.0,
               fees=round(float(fee[a:b].sum()), 2),
               sharpe=round(sr * math.sqrt(ANN), 2),
               days=int(len(d)), _sr=sr, _d=d)
    if sr0 is not None:
        out["dsr"] = round(psr(d, sr0), 3)
    return out


# --------------------------------------------------------------------------- hourly z on 5m stamps (intrabar)
def live_z_on_5m(H: P, M5: P, a, b, L=L0, W=W0):
    """At each 5m close, residual z using the last completed hourly bar's beta, rolling mean and sd."""
    Ah, Bh = H.leg(a), H.leg(b)
    xh, yh = np.log(Ah), np.log(Bh)
    beta = S.BETA_FN["ret_kalman"](xh, yh, W)
    # rolling mean/sd of the spread on hourly log prices, window L
    sh = xh - beta * yh
    s = pd.Series(sh)
    mu = s.rolling(L, min_periods=max(10, L // 2)).mean().to_numpy()
    sd = s.rolling(L, min_periods=max(10, L // 2)).std().to_numpy()
    # last completed hourly bar at each 5m timestamp: strict < 5m time (the hour that has already closed)
    j = H.idx.searchsorted(M5.idx, side="left") - 1
    A5, B5 = M5.leg(a), M5.leg(b)
    z = np.full(M5.n, np.nan)
    ok = j >= 0
    jj = np.where(ok, j, 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        z[ok] = (np.log(A5[ok]) - beta[jj[ok]] * np.log(B5[ok]) - mu[jj[ok]]) / sd[jj[ok]]
    qa, qb = S.shares_for("shares" if b == "QQQ" else "dollar", A5, B5, beta[jj], GROSS)
    # beta may be nan where j invalid
    qa = np.where(ok, qa, np.nan); qb = np.where(ok, qb, np.nan)
    return z, qa, qb, map_series(H.idx, hourly_hl(H, a, b) if False else None, M5.idx)


def build_intrabar(H: P, M5: P, keys, scan_hmask, hl_cache):
    rows = {}
    for k in keys:
        a, b = k.split("/")
        if a not in M5.px.columns or b not in M5.px.columns:
            continue
        if k not in hl_cache:
            hl_cache[k] = hourly_hl(H, a, b)
        Ah, Bh = H.leg(a), H.leg(b)
        xh, yh = np.log(Ah), np.log(Bh)
        beta = S.BETA_FN["ret_kalman"](xh, yh, W0)
        sh = xh - beta * yh
        mu = pd.Series(sh).rolling(L0, min_periods=max(10, L0 // 2)).mean().to_numpy()
        sd = pd.Series(sh).rolling(L0, min_periods=max(10, L0 // 2)).std().to_numpy()
        j = H.idx.searchsorted(M5.idx, side="left") - 1
        A5, B5 = M5.leg(a), M5.leg(b)
        z = np.full(M5.n, np.nan)
        ok = (j >= 0)
        jj = np.clip(j, 0, H.n - 1)
        with np.errstate(invalid="ignore", divide="ignore"):
            z[ok] = (np.log(A5[ok]) - beta[jj[ok]] * np.log(B5[ok]) - mu[jj[ok]]) / np.where(sd[jj[ok]] > 1e-12, sd[jj[ok]], np.nan)
        bmap = np.where(ok, beta[jj], np.nan)
        qa, qb = S.shares_for("shares" if b == "QQQ" else "dollar", A5, B5, bmap, GROSS)
        hl = map_series(H.idx, hl_cache[k], M5.idx)
        valid = ok & np.isfinite(A5) & np.isfinite(B5) & np.isfinite(z)
        al = valid & map_series(H.idx, H.bond.astype(float), M5.idx, 0.0).astype(bool)
        if scan_hmask is not None:
            al = al & (map_mask(H.idx, scan_hmask[k], M5.idx) if k in scan_hmask else False)
        rows[k] = dict(A=A5, B=B5, Z=z, qa=qa, qb=qb, hl=hl, valid=valid, al=al)
    U, keys = pack(rows)
    U["al"] = np.column_stack([rows[k]["al"] for k in keys])
    return U, keys


# --------------------------------------------------------------------------- walk-forward
def week_folds(idx, start_i, end_i):
    """Weekly OOS folds from start_i (inclusive) to end_i (exclusive), Monday NY open."""
    ny = idx.tz_convert("America/New_York")
    weeks = ny[start_i:end_i].to_period("W-SUN")
    folds, cur, last = [], start_i, None
    for i, w in enumerate(weeks):
        t = start_i + i
        if last is None:
            last = w
        if w != last:
            folds.append((cur, t))
            cur, last = t, w
    if cur < end_i:
        folds.append((cur, end_i))
    return [f for f in folds if f[1] - f[0] >= 2]


def nested_oos(U, panel, start, end, grid, stop_cfg, n_hold=2):
    """First n_hold folds trade the scaled live rule (with this stop layer); later folds trade the grid
    member with the best IS Sharpe on trades closed before the fold (fallback: the scaled rule)."""
    folds = week_folds(panel.idx, start, end)
    scaled = dict(LIVE, **{k: stop_cfg[k] for k in ("z_stop", "tk")})
    scaled["L"] = L0 * panel.scale
    picks, parts, fees, trades = [], [], [], []
    for fi, (a, b) in enumerate(folds):
        if fi < n_hold:
            cfg, why = scaled, "holdout_start"
        else:
            best, bs, why = scaled, -np.inf, "start_fallback"
            for g in grid:
                cfg = dict(scaled, **g)
                p, _, T = run(U, panel, cfg, start, end)
                Tis = T[T.exit < a]
                d = panel.daily(p, start, a)
                used = np.unique(panel.day[start:a] - panel.day[start]) if a > start else np.zeros(0, int)
                d = d[used] if len(used) else d
                sr = float(d.mean() / d.std()) if len(d) > 1 and d.std() > 0 else -np.inf
                if len(Tis) < 5:
                    sr = -np.inf
                if sr > bs:
                    best, bs, why = cfg, sr, f"is_sharpe={sr:.2f}"
            cfg = best
        p, f, T = run(U, panel, cfg, a, b)
        # fold runner already zeros al? run() uses U['al'] as-is but start/end bound the loop.
        # Trades can only open in [a,b) because start=a. Good.
        picks.append(dict(fold=fi, a=str(panel.idx[a]), b=str(panel.idx[b - 1]), cfg={k: cfg[k] for k in
                     ("z_in", "z_out", "z_stop", "tk", "L")}, why=why))
        parts.append((a, b, p, f, T))
        fees.append(f); trades.append(T)
    # stitch pnl: use each fold's p on its interval
    p_all = np.zeros(panel.n); f_all = np.zeros(panel.n)
    for a, b, p, f, T in parts:
        p_all[a:b] = p[a:b]; f_all[a:b] = f[a:b]
    T_all = pd.concat([T[(T.entry >= a) & (T.entry < b)] for a, b, p, f, T in parts], ignore_index=True) if parts else pd.DataFrame(columns=TC)
    return p_all, f_all, T_all, picks, folds


# --------------------------------------------------------------------------- reporting helpers
def adopt_ok(st, base, net_floor=0.90):
    """Win rate >= hourly, max DD no worse (less negative is better; equal allowed), net not materially worse
    (>= 90% of hourly net when hourly net > 0; not worse than hourly + $25 when hourly net <= 0)."""
    if st["trades"] < 8 or st["days"] < 10:
        return False, "too few OOS trades or days"
    if st["win_pct"] + 1e-9 < base["win_pct"]:
        return False, f"win rate {st['win_pct']} < hourly {base['win_pct']}"
    if st["max_dd"] < base["max_dd"] - 1e-9:          # more negative DD
        return False, f"max DD {st['max_dd']} worse than hourly {base['max_dd']}"
    if base["net"] > 0:
        if st["net"] < net_floor * base["net"] - 1e-9:
            return False, f"net {st['net']} < {net_floor:.0%} of hourly {base['net']}"
    else:
        if st["net"] < base["net"] - 25:
            return False, f"net {st['net']} worse than hourly {base['net']} by more than $25"
    return True, "pass"


def md_table(rows, cols):
    h = "| " + " | ".join(c[0] for c in cols) + " |"
    s = "| " + " | ".join("---" if c[1] != "n" else "---:" for c in cols) + " |"
    body = []
    for r in rows:
        cells = []
        for name, kind, key in cols:
            v = r.get(key, "")
            if v is None:
                cells.append("—")
            elif kind == "pct":
                cells.append(f"{v:.1f}")
            elif kind == "usd":
                cells.append(f"{v:+.2f}" if isinstance(v, (int, float)) else str(v))
            elif kind == "n":
                cells.append(str(v))
            elif kind == "f":
                cells.append(f"{v:.2f}" if isinstance(v, (int, float)) else str(v))
            else:
                cells.append(str(v))
        body.append("| " + " | ".join(cells) + " |")
    return "\n".join([h, s] + body)


# --------------------------------------------------------------------------- main
def main():
    t0 = time.time()
    print("loading panels…", flush=True)
    hourly_px = load_hourly()
    H = P(hourly_px, 60)
    panels = {60: H}
    for m in (30, 15, 5):
        panels[m] = P(load_px(m, hourly_px), m)
        print(f"  {m}m", panels[m].n, "bars", panels[m].idx[0], "→", panels[m].idx[-1],
              "days", pd.Series(panels[m].day).nunique(), flush=True)

    # common trade start: first 5m bar where scaled Kalman W and z L are valid, mapped to each panel
    M5 = panels[5]
    warm_bars = max(W0, L0, BOND0) * 12          # 1680 5m bars ~ 20-21 sessions
    # find first 5m index with a finite z on QQQ/MU as a proxy (core tickers present)
    proxy = pair_signal(M5, "MU", "QQQ", L0 * 12, W0 * 12)
    warm_i = int(np.argmax(proxy["valid"] & np.isfinite(proxy["Z"])))
    warm_i = max(warm_i, warm_bars)
    ts = M5.idx[warm_i].tz_convert("America/New_York")
    # start at the next regular open (9:30 ET) so every frequency shares the same session
    start_day = ts.normalize() + pd.Timedelta(days=0 if (ts.hour < 9 or (ts.hour == 9 and ts.minute <= 30)) else 1)
    trade_start_ts = None
    for _ in range(10):
        if start_day.weekday() < 5:
            cand = start_day + pd.Timedelta(hours=9, minutes=30)
            j = M5.idx.searchsorted(cand.tz_convert("UTC"))
            if j < M5.n and abs((M5.idx[j] - cand.tz_convert("UTC")).total_seconds()) < 6 * 3600:
                trade_start_ts = M5.idx[j]
                break
        start_day += pd.Timedelta(days=1)
    if trade_start_ts is None:
        trade_start_ts = M5.idx[warm_i]
    print("trade start", trade_start_ts, "warmup 5m bars", warm_i, flush=True)

    print("scanner (hourly)…", flush=True)
    scan_mask, scan_keys = build_scan_mask(H)
    core_keys = [f"{t}/QQQ" for t in M.QQQ_PAIRS if t in H.px]
    universes = {"core17": core_keys, "core+scan": scan_keys}
    print("  core", len(core_keys), "core+scan keys", len(scan_keys), flush=True)

    hl_cache = {}
    # precompute scaled-L universes per frequency (L=70 clock-hours)
    packed = {}  # (minutes, L_hours, univ) -> (U, keys, panel)
    print("signals…", flush=True)
    Ls_needed = sorted(set(RETUNE_L) | {L0})
    for minutes, panel in panels.items():
        for Lh in Ls_needed:
            L, W = Lh * panel.scale, W0 * panel.scale
            for uname, keys in universes.items():
                U, ks = build_universe(panel, keys, None if uname == "core17" else scan_mask, H, L, W, hl_cache)
                packed[(minutes, Lh, uname)] = (U, ks, panel)
        print(f"  {minutes}m done", flush=True)

    print("intrabar 5m z from hourly state…", flush=True)
    intra = {}
    for uname, keys in universes.items():
        intra[uname] = build_intrabar(H, M5, keys, None if uname == "core17" else scan_mask, hl_cache)

    # starts / ends per panel
    se = {m: (locate(panels[m].idx, trade_start_ts), panels[m].n) for m in panels}

    trials = []     # every (universe, name) Sharpe on the common OOS window, for DSR
    results = {}    # uname -> list of result dicts
    picks_out = {}

    def record(uname, name, panel, p, fee, T, a, b, cfg, kind, persist=1, extra=None):
        st = tstats(panel, p, fee, T, a, b)
        st.update(name=name, universe=uname, kind=kind, persist=persist,
                  cfg={k: cfg[k] for k in ("z_in", "z_out", "z_stop", "tk") if k in cfg},
                  start=str(panel.idx[a]), end=str(panel.idx[b - 1]), bars=int(b - a))
        if extra:
            st.update(extra)
        results.setdefault(uname, []).append(st)
        if st["days"] >= 5:
            trials.append(st["_sr"] * math.sqrt(ANN) if st["_sr"] else 0.0)
        return st

    print("simulations…", flush=True)
    grid = [dict(z_in=zi, z_out=zo, L=None, Lh=Lh)  # L filled per panel
            for Lh, zi, zo in itertools.product(RETUNE_L, RETUNE_ZIN, RETUNE_ZOUT)]

    for uname in universes:
        a60, b60 = se[60]
        # hourly live + A
        for tag, cfg in (("hourly live", LIVE), ("hourly A-stops", ASTOP)):
            U, ks, panel = packed[(60, L0, uname)]
            c = dict(cfg, L=L0)
            p, f, T = run(U, panel, c, a60, b60)
            record(uname, tag, panel, p, f, T, a60, b60, c, "hourly")
            print(f"  {uname} {tag}: n={len(T)} wr={tstats(panel,p,f,T,a60,b60)['win_pct']} net={p[a60:b60].sum():.1f}", flush=True)

        # scaled mid-freq + A, and retuned nested, per frequency
        for minutes in (30, 15, 5):
            panel = panels[minutes]
            a, b = se[minutes]
            U, ks, _ = packed[(minutes, L0, uname)]
            for tag, cfg in ((f"{minutes}m scaled", LIVE), (f"{minutes}m scaled + A-stops", ASTOP)):
                c = dict(cfg, L=L0 * panel.scale)
                p, f, T = run(U, panel, c, a, b)
                record(uname, tag, panel, p, f, T, a, b, c, "scaled")
            # nested retune, live stops and A stops separately
            for stop_name, stop_cfg in (("live stops", LIVE), ("A-stops", ASTOP)):
                g = [dict(z_in=x["z_in"], z_out=x["z_out"], L=x["Lh"] * panel.scale) for x in grid]
                # need U for each L; run nested with a custom loop so we can switch L
                # simpler: pre-run is expensive if we naively recompute inside. Do a dedicated stitch:
                p_all, f_all, T_all, picks, folds = nested_oos_multiL(
                    packed, minutes, uname, panel, a, b, RETUNE_L, RETUNE_ZIN, RETUNE_ZOUT, stop_cfg)
                st = record(uname, f"{minutes}m retuned nested ({stop_name})", panel, p_all, f_all, T_all, a, b,
                            dict(stop_cfg, L="nested"), "retuned", extra={"picks": picks})
                picks_out.setdefault(uname, {})[st["name"]] = picks
                print(f"  {uname} {minutes}m nested {stop_name}: wr={st['win_pct']} net={st['net']}", flush=True)

        # intrabar
        U, ks = intra[uname]
        a, b = se[5]
        for nmin in PERSIST_N:
            persist = max(1, int(round(nmin / 5)))
            for tag, cfg in ((f"intrabar persist {nmin}m", LIVE), (f"intrabar persist {nmin}m + A-stops", ASTOP)):
                c = dict(cfg, L=L0)
                p, f, T = run(U, M5, c, a, b, persist=persist)
                record(uname, tag, M5, p, f, T, a, b, c, "intrabar", persist=persist)
                print(f"  {uname} {tag}: wr={tstats(M5,p,f,T,a,b)['win_pct']} net={p[a:b].sum():.1f}", flush=True)

    n_trials = PRIOR_TRIALS + len(trials)
    # unique mid-freq variants actually simulated (not counting prior)
    n_here = 0
    for uname in universes:
        n_here += 2  # hourly live, A
        n_here += 3 * 2  # scaled ± A
        n_here += 3 * 2  # nested ± A
        n_here += len(PERSIST_N) * 2
        n_here += len(RETUNE_L) * len(RETUNE_ZIN) * len(RETUNE_ZOUT) * 3 * 2  # grid evaluated IS
    n_trials_strict = PRIOR_TRIALS + n_here
    srs = [x for x in trials if np.isfinite(x)]
    sr0 = dsr_sr0([s / math.sqrt(ANN) for s in srs], max(2, len(trials))) if len(srs) > 2 else 0.0
    # DSR uses per-period (daily) sr0
    daily_srs = []
    for uname, rows in results.items():
        for st in rows:
            if "_d" in st and len(st["_d"]) > 5 and st["_d"].std() > 0:
                daily_srs.append(float(st["_d"].mean() / st["_d"].std()))
    sr0 = dsr_sr0(daily_srs, n_trials_strict) if len(daily_srs) > 2 else 0.0
    for rows in results.values():
        for st in rows:
            st["dsr"] = round(psr(st["_d"], sr0), 3) if len(st.get("_d", [])) >= 10 else None
            st["n_trials"] = n_trials_strict

    # adoption vs hourly live on the same universe
    adoption = {}
    for uname, rows in results.items():
        base = next(r for r in rows if r["name"] == "hourly live")
        hits = []
        for r in rows:
            if r["name"] == "hourly live":
                continue
            ok, why = adopt_ok(r, base)
            r["vs_hourly"] = why
            r["passes"] = ok
            if ok:
                hits.append(r)
        adoption[uname] = [h["name"] for h in hits]

    out = dict(window=[str(trade_start_ts), str(WINDOW_END)],
               midfreq_data={"5m": [str(panels[5].idx[0]), str(panels[5].idx[-1]), int(panels[5].n)],
                             "15m": [str(panels[15].idx[0]), str(panels[15].idx[-1]), int(panels[15].n)],
                             "30m": [str(panels[30].idx[0]), str(panels[30].idx[-1]), int(panels[30].n)],
                             "60m_extended": [str(H.idx[0]), str(H.idx[-1]), int(H.n)]},
               hl_candle_caps={"5m_days": 17.4, "15m_days": 52.1, "30m_days": 104.1, "1h_days": 208.3,
                               "note": "Hyperliquid candleSnapshot returns at most 5000 candles"},
               costs=COST, risk=dict(max_open=MAX_OPEN, usd_stop=USD_STOP),
               n_trials=n_trials_strict, prior_trials=PRIOR_TRIALS, sr0_daily=sr0,
               warmup_note="Scaled Kalman W=140h and z L=70h need ~21 sessions of mid-freq bars; "
                           "all variants including hourly are scored from this common trade start to 2026-11-30.",
               universes={u: [{k: r[k] for k in r if k not in ("_d", "_sr", "picks")} | ({"picks": r["picks"]} if "picks" in r else {})
                              for r in rows] for u, rows in results.items()},
               adoption=adoption,
               seconds=round(time.time() - t0, 1))
    (ROOT / "results").mkdir(exist_ok=True)
    json.dump(_clean(out), open(ROOT / "results/statarb_midfreq.json", "w"), indent=1)
    write_report(out, results)
    print("wrote results/statarb_midfreq.json and docs/statarb_midfreq.md in", out["seconds"], "s", flush=True)
    print("ADOPTION", adoption, flush=True)


def nested_oos_multiL(packed, minutes, uname, panel, start, end, Ls, zins, zouts, stop_cfg, n_hold=2):
    """Nested WF where L is part of the grid; signals already packed for each L."""
    folds = week_folds(panel.idx, start, end)
    cache = {}  # (Lh, zin, zout) -> (p, f, T)

    def get(Lh, zin, zout):
        key = (Lh, zin, zout)
        if key not in cache:
            U, ks, _ = packed[(minutes, Lh, uname)]
            cfg = dict(stop_cfg, z_in=zin, z_out=zout, L=Lh * panel.scale)
            cache[key] = run(U, panel, cfg, start, end)
        return cache[key]

    scaled = (L0, stop_cfg["z_in"], stop_cfg["z_out"])
    p_all = np.zeros(panel.n); f_all = np.zeros(panel.n)
    trades, picks = [], []
    for fi, (a, b) in enumerate(folds):
        if fi < n_hold:
            pick, why = scaled, "holdout_start"
        else:
            best, bs, why = scaled, -np.inf, "start_fallback"
            for Lh, zin, zout in itertools.product(Ls, zins, zouts):
                p, f, T = get(Lh, zin, zout)
                Tis = T[T.exit < a]
                if len(Tis) < 5:
                    continue
                d = panel.daily(p, start, a)
                used = np.unique(panel.day[start:a] - panel.day[start]) if a > start else np.zeros(0, int)
                d = d[used] if len(used) else d
                sr = float(d.mean() / d.std()) if len(d) > 1 and d.std() > 0 else -np.inf
                if sr > bs:
                    best, bs, why = (Lh, zin, zout), sr, f"is_sharpe={sr:.2f}"
            pick = best
        p, f, T = get(*pick)
        p_all[a:b] = p[a:b]; f_all[a:b] = f[a:b]
        trades.append(T[(T.entry >= a) & (T.entry < b)])
        picks.append(dict(fold=fi, a=str(panel.idx[a]), b=str(panel.idx[min(b - 1, panel.n - 1)]),
                          Lh=pick[0], z_in=pick[1], z_out=pick[2], z_stop=stop_cfg["z_stop"], tk=stop_cfg["tk"], why=why))
    T_all = pd.concat(trades, ignore_index=True) if trades else pd.DataFrame(columns=TC)
    return p_all, f_all, T_all, picks, folds


def _clean(x):
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, (np.floating, float)):
        return None if not np.isfinite(x) else float(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.bool_,)):
        return bool(x)
    return x


def write_report(out, results):
    cols = [("Variant", "s", "name"), ("Trades", "n", "trades"), ("Win %", "pct", "win_pct"),
            ("Net $", "usd", "net"), ("Max DD $", "usd", "max_dd"), ("PF", "f", "pf"),
            ("Avg win", "usd", "avg_win"), ("Avg loss", "usd", "avg_loss"), ("Fees $", "usd", "fees"),
            ("Sharpe", "f", "sharpe"), ("DSR", "f", "dsr"), ("Vs hourly", "s", "vs_hourly")]
    lines = [
        "# Stat-arb mid-frequency backtest",
        "",
        "Paper research only. Same costs as the live hourly rule (taker 4.5 bp + 3 bp slip per leg per side, "
        "funding 6.5%/3% year, next-bar fills, max 8 open pairs, $150 stop). Universes: the core 17 QQQ pairs, "
        "and core + the research scanner (same `statarb_scan.RULES` as the published 1-year study).",
        "",
        "## Window",
        "",
        f"- Mid-frequency data is yfinance 5m / 15m / 30m, `{out['midfreq_data']['5m'][0]}` → last complete session `{out['window'][1]}` "
        f"({out['midfreq_data']['5m'][2]} 5m bars). Yahoo only serves ~60 trading days of these intervals.",
        f"- Hyperliquid `candleSnapshot` returns at most 5,000 candles: **~17 days of 5m**, ~52 days of 15m, ~104 days of 30m, ~208 days of 1h. "
        "That is shorter than yfinance for 5m, so a live 5m book could not be warmed from HL candles alone.",
        f"- The hourly live rule is scored on **the same common trade window**: `{out['window'][0]}` → `{out['window'][1]}`. "
        + out["warmup_note"],
        "- Half-life for the time stop is the hourly 450-bar estimator (the mid-freq history is shorter than 450 hours), mapped onto mid-freq bars.",
        f"- DSR uses n_trials = {out['n_trials']} (prior published research {out['prior_trials']} + every mid-freq grid / variant evaluated here).",
        "",
        "Adoption (out of sample, this window): win rate ≥ hourly, max drawdown no worse, net at least 90% of hourly "
        "(or not more than $25 worse if hourly net is ≤ 0). At least 8 trades and 10 sessions.",
        "",
    ]
    for uname in ("core17", "core+scan"):
        rows = results[uname]
        lines += [f"## {uname}", "", md_table(rows, cols), ""]
        adopted = [r["name"] for r in rows if r.get("passes")]
        if adopted:
            lines.append("Passes adoption: **" + ", ".join(adopted) + ".**")
        else:
            lines.append("**No variant passes the adoption criteria on this universe.**")
        lines.append("")
        # nested picks
        for r in rows:
            if r.get("picks"):
                lines.append(f"Nested picks — {r['name']}:")
                lines.append("")
                for p in r["picks"]:
                    lines.append(f"- fold {p['fold']}: L={p.get('Lh')}h, z_in={p.get('z_in')}, z_out={p.get('z_out')} "
                                 f"({p.get('why')})  {p.get('a','')[:10]} → {p.get('b','')[:10]}")
                lines.append("")
    both = set(out["adoption"].get("core17") or []) & set(out["adoption"].get("core+scan") or [])
    lines += ["## Decision", ""]
    if both:
        lines.append("Variants that pass on **both** universes: " + ", ".join(sorted(both)) + 
                     ". A paper book C can be added for the best of these.")
    elif out["adoption"].get("core+scan"):
        lines.append("Passes on core+scan (the live engine's universe) only: " +
                     ", ".join(out["adoption"]["core+scan"]) + ". Core17 did not agree.")
    else:
        lines.append("**No mid-frequency variant passed the adoption criteria.** The live hourly book is unchanged; no paper book C was added.")
    lines += ["", f"_Generated in {out['seconds']}s. Paper only._", ""]
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs/statarb_midfreq.md").write_text("\n".join(lines))


if __name__ == "__main__":
    main()
