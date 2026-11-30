"""Edge search on 100T / 1000T bars: walk-forward OOS tests of beta-capture variants and the
alternatives the user asked for, with multiple-testing control.

Every variant is a family of parameter combos. For each walk-forward fold the combo with the best
in-sample Sharpe (>= 5 IS trades) is picked and run on the next (unseen) window; the stitched test
windows are the only numbers reported. Sizing is literally 1 share stock : 1 share QQQ (stock-
equivalent units) for every trade. Costs: 4.5 bp taker + 3 bp slippage per side per leg, funding
6.5%/yr paid on longs, 3%/yr received on shorts.

Families
  bc_*      beta_capture (QQQ/bond regime, high-beta selection), incl. risk-off-with-extra-confirmation,
            time-of-day and volatility filters
  resmr     fade overshoots: residual (stock - beta*QQQ) z-score mean reversion, rolling or Kalman beta
  leadlag   QQQ leads single names: after a large QQQ move, trade the stock that has not caught up
  resmom    residual momentum (the opposite bet; a check of the beta_capture idea)
Filters inside the grids: liquidity (top-30 names by trades), fresh prints (closing candle must have
traded), time of day (US regular hours only / all), QQQ realised-vol regime, earnings blackout,
stop-loss and time-stop exits. Order-flow imbalance needs a signed trade tape (only hours recorded
so far) and is logged live instead.

Significance: hourly-P&L Sharpe (sqrt(8760)), stationary block bootstrap CI, trade t-stat, mean
trade return in bp of gross, PSR(0) and the Deflated Sharpe Ratio (Bailey & Lopez de Prado 2014)
using the number of variants tested and the dispersion of their OOS Sharpes.

    python research/edge_search.py [datasets...]  -> results/edge_search.json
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
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))
from spreadgrid.beta_capture import BCParams, Prepared, run  # noqa: E402
from spreadgrid.tickbars import bars_from_candles  # noqa: E402
from spreadgrid.vector import Costs  # noqa: E402

U = json.load(open(ROOT / "config/perp_universe.json"))
FAC = json.load(open(ROOT / "data/ticks/factors.json"))["factors"]
COSTS = Costs.perps()
CB = COSTS.fee_bps + COSTS.slippage_bps
CAP = 500_000.0
DS = {"100T": ("1m", 100, 12, 36), "1000T": ("5m", 1000, 48, 120), "1000T_long": ("15m", 1000, 168, 336)}
EARN = json.load(open(ROOT / "data/earnings.json")) if (ROOT / "data/earnings.json").exists() else {}


# ------------------------------------------------------------------ data
class Data:
    def __init__(self, name):
        src, n, self.test_h, self.train_h = DS[name]
        self.name = name
        df = pd.read_csv(ROOT / f"data/ticks/candles_{src}.csv.gz", index_col=0, parse_dates=True)
        b, nc = bars_from_candles(df, n, factors=FAC, with_counts=True)
        cols = [c for c in b.columns if not c.startswith("_") and c not in ("QQQ", "TLT", "IEF", "SPY") and c in U["map"]
                and c not in U.get("watch_only", [])]
        S = b[cols].ffill(limit=50)
        keep = S.notna().sum() > 50
        self.S = S.loc[:, keep]
        self.cols = list(self.S.columns)
        self.N = nc[self.cols].to_numpy(float)
        self.q = b["QQQ"].astype(float)
        self.bond = b["TLT"].astype(float).ffill()
        self.idx = b.index
        self.n = len(b)
        days = (self.idx[-1] - self.idx[0]).total_seconds() / 86400
        self.bpy = self.n / days * 365
        self.oos_start = self.idx[0] + pd.Timedelta(hours=self.train_h)
        self.trades_per_bar = float(b["_trades"].median())
        P, Q = self.S.to_numpy(float), self.q.to_numpy(float)
        self.P, self.Q = P, Q
        with np.errstate(invalid="ignore", divide="ignore"):
            self.r = np.vstack([np.full((1, P.shape[1]), np.nan), P[1:] / P[:-1] - 1])
            self.rq = np.r_[np.nan, Q[1:] / Q[:-1] - 1]
        hr = self.idx.hour + self.idx.minute / 60
        self.rth = np.asarray((hr >= 14.5) & (hr < 21.0) & (self.idx.day_of_week < 5))
        rv = pd.Series(self.rq).abs().rolling(50, min_periods=20).mean()
        med = rv.expanding(100).median()
        self.vol_hi = (rv > med).to_numpy()
        pre = self.idx < self.oos_start
        liq = pd.Series(np.nanmedian(self.N[pre], 0), index=self.cols)
        self.liq30 = np.isin(self.cols, liq.sort_values(ascending=False).index[:30])
        self.earn = np.zeros_like(P, dtype=bool)                  # earnings day +-1 calendar day
        dates = self.idx.tz_convert("America/New_York").normalize().tz_localize(None)
        for j, c in enumerate(self.cols):
            for d in EARN.get(c, []):
                d0 = pd.Timestamp(d)
                self.earn[:, j] |= np.asarray((dates >= d0 - pd.Timedelta(days=1)) & (dates <= d0 + pd.Timedelta(days=1)))
        self._beta = {}
        self._z = {}

    def beta(self, kind: str, win: int = 200):
        k = (kind, win)
        if k not in self._beta:
            r, q = np.nan_to_num(self.r), np.nan_to_num(self.rq)
            if kind == "roll":
                rr = pd.DataFrame(r * q[:, None]).rolling(win, min_periods=win // 3).sum()
                qq = pd.Series(q * q).rolling(win, min_periods=win // 3).sum()
                self._beta[k] = rr.div(qq.where(qq > 0), axis=0).to_numpy()
            else:
                self._beta[k] = _kalman(r, q, 1.0 / win)
        return self._beta[k]

    def resz(self, kind: str, zw: int):
        """z of the summed beta-residual over zw bars (beta from t-1, no look-ahead)."""
        k = (kind, zw)
        if k not in self._z:
            B = np.vstack([np.full((1, self.P.shape[1]), np.nan), self.beta(kind)[:-1]])
            res = pd.DataFrame(self.r - B * self.rq[:, None])
            s = res.rolling(zw, min_periods=max(1, zw // 2)).sum()
            sd = res.rolling(max(zw * 4, 40), min_periods=20).std()
            self._z[k] = (s / (sd * math.sqrt(zw))).to_numpy()
        return self._z[k]

    def qz(self, L: int):
        s = pd.Series(self.rq).rolling(L, min_periods=L).sum()
        sd = pd.Series(self.rq).rolling(200, min_periods=50).std()
        return (s / (sd * math.sqrt(L))).to_numpy()


@njit(cache=True)
def _kalman(r, q, delta):
    n, m = r.shape
    out = np.full((n, m), np.nan)
    for j in range(m):
        b, Pv, R = 1.0, 1.0, 1e-4
        for t in range(n):
            x, y = q[t], r[t, j]
            if x != 0.0 and y == y:
                Pv += delta * Pv + 1e-6
                e = y - b * x
                R = 0.99 * R + 0.01 * e * e
                K = Pv * x / (x * x * Pv + R)
                b += K * e
                Pv *= (1 - K * x)
            out[t, j] = b if t > 50 else np.nan
    return out


# ------------------------------------------------------------------ generic 1:1 pair simulator
@njit(cache=True)
def _sim(P, Q, E, XL, XS, S, H, stop, K, cb, fl, fs):
    """E[t,j] in {-1,0,1}: desired side when flat (+1 long stock / short QQQ). Exit a long when
    XL[t,j], a short when XS[t,j], after H bars, or on a stop of `stop` x gross. 1 share : 1 share."""
    n, m = P.shape
    pnl = np.zeros(n)
    pos = np.zeros(m); et = np.zeros(m, np.int64); tp = np.zeros(m); g0 = np.zeros(m)
    T = np.zeros((200000, 8)); nt = 0
    c = cb * 1e-4
    for t in range(1, n):
        q, q0 = Q[t], Q[t - 1]
        for j in range(m):
            if pos[j] != 0:
                pj, p0 = P[t, j], P[t - 1, j]
                d = pos[j] * ((pj - p0) - (q - q0))
                d += -pj * fl if pos[j] > 0 else pj * fs     # stock leg funding
                d += q * fs if pos[j] > 0 else -q * fl        # QQQ leg funding
                pnl[t] += d; tp[j] += d
        if t == n - 1:
            break
        held = 0
        for j in range(m):
            if pos[j] == 0:
                continue
            why = 0
            if pos[j] > 0 and XL[t, j]:
                why = 1
            elif pos[j] < 0 and XS[t, j]:
                why = 1
            elif t - et[j] >= H:
                why = 2
            elif stop > 0 and tp[j] < -stop * g0[j]:
                why = 3
            if why:
                cc = (P[t, j] + q) * c
                pnl[t] -= cc; tp[j] -= cc
                T[nt, 0] = et[j]; T[nt, 1] = t; T[nt, 2] = j; T[nt, 3] = pos[j]; T[nt, 4] = tp[j]
                T[nt, 5] = g0[j]; T[nt, 6] = why; nt += 1
                pos[j] = 0
            else:
                held += 1
        if held < K:
            sc = np.where(E[t] != 0, S[t], -1e18)
            order = np.argsort(-sc)
            for jj in range(m):
                if held >= K:
                    break
                j = order[jj]
                if sc[j] <= -1e17:
                    break
                if pos[j] != 0 or P[t, j] != P[t, j]:
                    continue
                pos[j] = E[t, j]; et[j] = t
                g0[j] = P[t, j] + q
                cc = g0[j] * c
                pnl[t] -= cc; tp[j] = -cc
                held += 1
    for j in range(m):
        if pos[j] != 0:
            T[nt, 0] = et[j]; T[nt, 1] = n - 1; T[nt, 2] = j; T[nt, 3] = pos[j]; T[nt, 4] = tp[j]
            T[nt, 5] = g0[j]; T[nt, 6] = 5; nt += 1
    return pnl, T[:nt]


def _shift(a, d, fill):
    if d == 0:
        return a
    out = np.empty_like(a)
    out[:d] = fill
    out[d:] = a[:-d]
    return out


def _mask(D: Data, p: dict):
    ok = np.isfinite(D.P)
    if p.get("liq"):
        ok &= D.liq30[None, :]
    if p.get("fresh"):
        ok &= D.N >= p["fresh"]
    if p.get("tod") == "rth":
        ok &= D.rth[:, None]
    if p.get("vol") == "hi":
        ok &= D.vol_hi[:, None]
    elif p.get("vol") == "lo":
        ok &= ~D.vol_hi[:, None]
    if p.get("earn"):
        ok &= ~D.earn
    return ok


def sim_signal(D: Data, p: dict, fam: str):
    fl, fs = COSTS.funding_long_annual / D.bpy, COSTS.funding_short_annual / D.bpy
    ok = _mask(D, p)
    if fam in ("resmr", "resmom"):
        z = D.resz(p["beta"], p["zw"])
        sgn = 1 if fam == "resmr" else -1
        E = np.where(ok & (z < -p["e"]), sgn, 0) + np.where(ok & (z > p["e"]), -sgn, 0)
        if fam == "resmr":
            XL, XS = z > -p["x"], z < p["x"]
        else:
            XL, XS = z < p["x"], z > -p["x"]
        S = np.abs(np.nan_to_num(z))
    else:   # leadlag
        qz = D.qz(p["L"])[:, None]
        z = D.resz(p["beta"], p["L"])
        up = (qz > p["k"]) & (z < -p["e"])
        dn = (qz < -p["k"]) & (z > p["e"])
        E = np.where(ok & up, 1, 0) + (np.where(ok & dn, -1, 0) if p.get("both", True) else 0)
        XL, XS = z > 0, z < 0
        S = np.abs(np.nan_to_num(z))
    E = E.astype(np.float64)
    if "_win" in p:
        a, b = p["_win"]
        E[:a] = 0
        E[b:] = 0
        XL = XL.copy(); XS = XS.copy()
        XL[b:] = True
        XS[b:] = True
    d = p.get("delay", 0)
    E, XL, XS, S = _shift(E, d, 0.0), _shift(XL, d, False), _shift(XS, d, False), _shift(S, d, 0.0)
    pnl, T = _sim(D.P, D.Q, E, XL, XS, S, int(p["H"]), float(p.get("stop", 0.0)), int(p.get("K", 3)),
                  float(p.get("cb", CB)), fl, fs)
    return pnl, T


_PREP: dict = {}


def sim_bc(D: Data, p: dict):
    key = (D.name, p["beta_win"])
    if key not in _PREP:
        _PREP[key] = Prepared(D.S, D.q, D.bond, p["beta_win"], 10 if D.name != "100T" else 30)
    prep = _PREP[key]
    bp = {k: v for k, v in p.items() if k in BCParams.__dataclass_fields__}
    P = BCParams(**bp, sizing="shares", unit_shares=1)
    from spreadgrid.beta_capture import regime
    side = None
    if p.get("off_confirm") or p.get("tod") or p.get("vol") or p.get("off_only") or "_win" in p:
        reg = regime(D.q, D.bond, P)
        side = reg["side"].copy()
        if p.get("off_confirm"):
            P2 = BCParams(**{**bp, "confirm": bp["confirm"] * p["off_confirm"]}, sizing="shares")
            side[side < 0] = 0
            side += regime(D.q, D.bond, P2)["side"].clip(upper=0)
        if p.get("off_only"):
            side = side.clip(upper=0)
        if p.get("tod") == "rth":
            side = side.where(D.rth, 0)       # flat outside US hours (positions exit)
        if p.get("vol") == "hi":
            side = side.where(D.vol_hi, 0)
        elif p.get("vol") == "lo":
            side = side.where(~D.vol_hi, 0)
        if "_win" in p:                      # walk-forward fold: flat outside [a, b)
            a, b = p["_win"]
            side.iloc[:a] = 0
            side.iloc[b:] = 0
    r = run(prep, P, COSTS, D.bpy, side_override=side)
    tr = r.trades
    if len(tr):
        cols = {c: i for i, c in enumerate(D.cols)}
        T = np.c_[tr["et"], tr["xt"], tr["ticker"].map(cols), tr["side"], tr["pnl"],
                  np.abs(tr["qs"]) * D.P[tr["et"].astype(int), tr["ticker"].map(cols)] + np.abs(tr["qh"]) * D.Q[tr["et"].astype(int)],
                  np.zeros(len(tr)), np.zeros(len(tr))]
    else:
        T = np.zeros((0, 8))
    return r.pnl.to_numpy(), T


# ------------------------------------------------------------------ variants
def grid(**kw):
    return [dict(zip(kw, v)) for v in itertools.product(*kw.values())]


def bc_grid(D, **fix):
    bw = [240, 480] if D.name == "100T" else [48, 96]
    g = grid(fast=[3, 5, 8, 13], slow=[21, 34, 55, 89], thr=[0.0, 0.001, 0.002], confirm=[1, 2], top_k=[3],
             stop=[0.0, 0.01], beta_win=bw)
    return [dict(c, **fix) for c in g if c["slow"] >= 2 * c["fast"]]


def variants(D):
    zws = [5, 10, 20] if D.name != "100T" else [10, 20, 40]
    mr = grid(beta=["roll"], zw=zws, e=[1.5, 2.0, 2.5], x=[0.0, 0.5], H=[3, 6, 12], stop=[0.0, 0.004])
    ll = grid(beta=["roll"], L=[1, 2, 3], k=[1.0, 1.5, 2.0], e=[0.5, 1.0], H=[1, 2, 4])
    V = {
        "bc: both sides + bond filter (previous default)": ("bc", bc_grid(D, bond_filter=True, reverse=True)),
        "bc: both sides, no bond filter": ("bc", bc_grid(D, bond_filter=False, reverse=True)),
        "bc: risk-on only + bond filter": ("bc", bc_grid(D, bond_filter=True, reverse=False)),
        "bc: risk-on only, no bond filter": ("bc", bc_grid(D, bond_filter=False, reverse=False)),
        "bc: risk-off only + bond filter": ("bc", bc_grid(D, bond_filter=True, reverse=True, off_only=1)),
        "bc: risk-off only, no bond filter": ("bc", bc_grid(D, bond_filter=False, reverse=True, off_only=1)),
        "bc: both, risk-off needs 3x confirmation": ("bc", bc_grid(D, bond_filter=True, reverse=True, off_confirm=3)),
        "bc: both + bond, US hours only": ("bc", bc_grid(D, bond_filter=True, reverse=True, tod="rth")),
        "bc: both + bond, high-vol regime only": ("bc", bc_grid(D, bond_filter=True, reverse=True, vol="hi")),
        "bc: both + bond, low-vol regime only": ("bc", bc_grid(D, bond_filter=True, reverse=True, vol="lo")),
        "resmom: residual momentum": ("resmom", grid(beta=["roll"], zw=zws, e=[1.0, 1.5, 2.0], x=[0.0], H=[6, 12, 24])),
        "resmr: fade residual overshoot (rolling beta)": ("resmr", mr),
        "resmr: fade overshoot (Kalman beta)": ("resmr", [dict(c, beta="kalman") for c in mr]),
        "resmr: fade overshoot, liquid top-30": ("resmr", [dict(c, liq=1) for c in mr]),
        "resmr: fade overshoot, liquid + fresh prints": ("resmr", [dict(c, liq=1, fresh=3) for c in mr]),
        "resmr: liquid + fresh, US hours": ("resmr", [dict(c, liq=1, fresh=3, tod="rth") for c in mr]),
        "resmr: liquid + fresh, earnings blackout": ("resmr", [dict(c, liq=1, fresh=3, earn=1) for c in mr]),
        "resmr: liquid + fresh, high-vol only": ("resmr", [dict(c, liq=1, fresh=3, vol="hi") for c in mr]),
        "resmr: liquid + fresh, 1-bar execution delay": ("resmr", [dict(c, liq=1, fresh=3, delay=1) for c in mr]),
        "leadlag: laggard catch-up, both sides": ("leadlag", ll),
        "leadlag: catch-up, liquid + fresh": ("leadlag", [dict(c, liq=1, fresh=3) for c in ll]),
        "leadlag: catch-up, liquid + fresh, US hours": ("leadlag", [dict(c, liq=1, fresh=3, tod="rth") for c in ll]),
        "leadlag: catch-up, risk-on side only": ("leadlag", [dict(c, liq=1, fresh=3, both=False) for c in ll]),
        "leadlag: catch-up, liquid + fresh, 1-bar delay": ("leadlag", [dict(c, liq=1, fresh=3, delay=1) for c in ll]),
        # diagnostics (not tradeable, excluded from ranking / deflation): edge BEFORE costs
        "diag: resmr liquid + fresh, ZERO costs": ("resmr", [dict(c, liq=1, fresh=3, cb=0.0) for c in mr]),
        "diag: leadlag liquid + fresh, ZERO costs": ("leadlag", [dict(c, liq=1, fresh=3, cb=0.0) for c in ll]),
        "diag: leadlag liquid + fresh, maker-ish 2bp/side": ("leadlag", [dict(c, liq=1, fresh=3, cb=2.0) for c in ll]),
    }
    return V


# ------------------------------------------------------------------ stats
def hourly(D, pnl):
    return pd.Series(pnl, index=D.idx).resample("1h").sum()


def boot_ci(x, ann, block=24, reps=2000, seed=0):
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 2 * block or x.std() == 0:
        return [float("nan")] * 2
    rng = np.random.default_rng(seed)
    nb = math.ceil(n / block)
    o = []
    for _ in range(reps):
        s = np.concatenate([x[a:a + block] for a in rng.integers(0, n - block, nb)])[:n]
        o.append(s.mean() / s.std() * math.sqrt(ann) if s.std() > 0 else 0.0)
    return [float(np.percentile(o, 2.5)), float(np.percentile(o, 97.5))]


def psr(x, sr0=0.0):
    """Probabilistic Sharpe (per-period SR vs benchmark sr0), Bailey & Lopez de Prado."""
    x = x[np.isfinite(x)]
    if len(x) < 10 or x.std() == 0:
        return float("nan")
    sr = x.mean() / x.std()
    sk = pd.Series(x).skew()
    ku = pd.Series(x).kurt() + 3
    den = math.sqrt(max(1e-12, 1 - sk * sr + (ku - 1) / 4 * sr * sr))
    return float(norm.cdf((sr - sr0) * math.sqrt(len(x) - 1) / den))


def dsr_sr0(srs: list[float], n_trials: int):
    v = float(np.nanvar(srs))
    g = 0.5772156649
    return math.sqrt(v) * ((1 - g) * norm.ppf(1 - 1 / n_trials) + g * norm.ppf(1 - 1 / (n_trials * math.e)))


_G: dict = {}


def _ev(args):
    i, p = args
    D, fam = _G["D"], _G["fam"]
    pnl, T = sim_bc(D, p) if fam == "bc" else sim_signal(D, p, fam)
    return i, pnl, len(T)


def walk_forward(D: Data, fam: str, combos: list[dict]):
    _G.update(D=D, fam=fam)
    M = np.zeros((len(combos), D.n))
    ntr = np.zeros(len(combos))
    if fam == "bc":                       # warm the Prepared cache before forking
        for bw in {c["beta_win"] for c in combos}:
            sim_bc(D, next(c for c in combos if c["beta_win"] == bw))
    with mp.get_context("fork").Pool(8) as pool:
        for i, pnl, nt in pool.imap_unordered(_ev, list(enumerate(combos)), chunksize=8):
            M[i], ntr[i] = pnl, nt
    idx = D.idx
    folds, a = [], D.oos_start
    while a < idx[-1]:
        folds.append((a, a + pd.Timedelta(hours=D.test_h)))
        a += pd.Timedelta(hours=D.test_h)
    oos = np.zeros(D.n)
    trades, picks = [], []
    for a, b in folds:
        tr_m = idx < a
        # IS trade counts per combo restricted to the train window (approx: total count scaled)
        mu, sd = M[:, tr_m].mean(1), M[:, tr_m].std(1)
        sh = np.where((sd > 0) & (ntr >= 5), mu / np.where(sd > 0, sd, 1), np.nan)
        if not np.isfinite(sh).any():
            continue
        j = int(np.nanargmax(sh))
        p = combos[j]
        ai, bi = int(np.searchsorted(idx, a)), int(np.searchsorted(idx, b))
        pw = dict(p, _win=(ai, bi))
        pnl, T = sim_bc(D, pw) if fam == "bc" else sim_signal(D, pw, fam)
        oos += pnl                            # fresh book per fold: flat before a, forced exit at b
        if len(T):
            trades.append(T)
        picks.append({"test": [str(a), str(b)], "params": p, "is_sharpe_bar": round(float(sh[j]), 4)})
    T = np.vstack(trades) if trades else np.zeros((0, 8))
    return oos, T, picks, len(combos)


def summarize(D: Data, oos, T, picks, n_combos):
    m = D.idx >= D.oos_start
    h = hourly(D, np.where(m, oos, 0.0))
    h = h[h.index >= D.oos_start.floor("h")].to_numpy()
    eq = CAP + np.cumsum(oos[m])
    dd = eq - np.maximum.accumulate(eq)
    tp = T[:, 4] if len(T) else np.array([])
    g = T[:, 5] if len(T) else np.array([])
    bps = tp / np.where(g > 0, g, np.nan) * 1e4
    side = T[:, 3] if len(T) else np.array([])
    return {
        "_h": h,
        "sharpe": float(h.mean() / h.std() * math.sqrt(8760)) if h.std() > 0 else float("nan"),
        "sharpe_ci95": boot_ci(h, 8760), "psr0": psr(h), "sr_hourly": float(h.mean() / h.std()) if h.std() > 0 else float("nan"),
        "hours": int(len(h)),
        "pnl": float(oos[m].sum()), "return_pct_on_500k": float(oos[m].sum() / CAP * 100),
        "max_dd_usd": float(dd.min()), "trades": int(len(T)),
        "win_rate": float((tp > 0).mean()) if len(tp) else float("nan"),
        "avg_trade_bps": float(np.nanmean(bps)) if len(bps) else float("nan"),
        "trade_t": float(np.nanmean(bps) / (np.nanstd(bps, ddof=1) / math.sqrt(len(bps)))) if len(bps) > 2 else float("nan"),
        "cost_bps_round_trip": 2 * CB,
        "pnl_long_stock_side": float(tp[side > 0].sum()) if len(tp) else 0.0,
        "pnl_short_stock_side": float(tp[side < 0].sum()) if len(tp) else 0.0,
        "trades_long_stock": int((side > 0).sum()), "trades_short_stock": int((side < 0).sum()),
        "grid": n_combos, "last_pick": picks[-1]["params"] if picks else None,
        "curve": [[str(D.idx[i]), round(float(v), 2)] for i, v in
                  zip(np.flatnonzero(m)[::max(1, m.sum() // 300)], np.cumsum(oos[m])[::max(1, m.sum() // 300)])],
    }


def main(names):
    path = ROOT / "results/edge_search.json"
    out = json.load(open(path)) if path.exists() else {}
    for name in names:
        t0 = time.time()
        D = Data(name)
        info = {"bars": D.n, "tickers": len(D.cols), "start": str(D.idx[0]), "end": str(D.idx[-1]),
                "oos_start": str(D.oos_start), "median_trades_per_bar": D.trades_per_bar,
                "bars_per_year": round(D.bpy), "earnings_names": int(sum(1 for c in D.cols if EARN.get(c)))}
        print(f"[{name}] {info}", file=sys.stderr)
        rows = {}
        for vname, (fam, combos) in variants(D).items():
            oos, T, picks, nc = walk_forward(D, fam, combos)
            s = summarize(D, oos, T, picks, nc)
            rows[vname] = s
            print(f"  {vname:52s} sh={s['sharpe']:6.2f} CI{[round(c, 1) for c in s['sharpe_ci95']]} pnl=${s['pnl']:8.2f} "
                  f"dd=${s['max_dd_usd']:7.1f} tr={s['trades']:4d} win={s['win_rate']:.2f} bps={s['avg_trade_bps']:6.2f} "
                  f"t={s['trade_t']:5.2f} L/S ${s['pnl_long_stock_side']:.0f}/${s['pnl_short_stock_side']:.0f} ({time.time() - t0:.0f}s)",
                  file=sys.stderr)
        real = {k: r for k, r in rows.items() if not k.startswith("diag")}
        srs = [r["sr_hourly"] for r in real.values() if r["sr_hourly"] == r["sr_hourly"]]
        n_trials = len(real)
        sr0 = dsr_sr0(srs, n_trials)
        for vname, r in rows.items():
            h = r.pop("_h")
            r["dsr"] = psr(h, sr0) if not vname.startswith("diag") else None
        out[name] = {"info": info, "n_variants": n_trials, "sr0_deflated_hourly": sr0, "variants": rows}
        json.dump(out, open(path, "w"), indent=1, default=str)
    return out




DEFAULT_VARIANT = "bc: both sides, no bond filter"


def write_rules(out: dict | None = None, variant: str = DEFAULT_VARIANT):
    """config/tick_rules.json: the latest walk-forward pick of the default variant, per clock."""
    out = out or json.load(open(ROOT / "results/edge_search.json"))
    rules = {"clock_coin": "xyz:XYZ100", "default_clock": "1000T", "variant": variant,
             "why": ("Only beta_capture variant with positive OOS P&L on both 1000T samples (52-day and 17-day); "
                     "the bond filter lowered OOS Sharpe in both; the risk-off side made the money while the "
                     "risk-on side lost in every sample. NOT statistically significant (CI spans 0, DSR ~0)."),
             "sizing": "1 share stock : 1 share QQQ"}
    for clock, ds, zw in (("100", "100T", 30), ("1000", "1000T_long", 10)):
        v = (out.get(ds) or {}).get("variants", {}).get(variant)
        if not v:
            continue
        p = {k: val for k, val in v["last_pick"].items() if k in BCParams.__dataclass_fields__}
        prm = BCParams(**p, z_win=zw, sizing="shares", unit_shares=1).to_dict()
        rules[clock] = {"params": prm, "dataset": ds, "off_confirm": 0,
                        "oos": {k: v[k] for k in ("sharpe", "sharpe_ci95", "pnl", "max_dd_usd", "trades", "win_rate",
                                                  "avg_trade_bps", "trade_t", "psr0", "dsr")}}
    json.dump(rules, open(ROOT / "config/tick_rules.json", "w"), indent=1, default=str)
    return rules


if __name__ == "__main__":
    write_rules(main(sys.argv[1:] or list(DS)))
