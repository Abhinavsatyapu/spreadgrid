"""Institutional stat-arb candidates vs the Live rule (PAPER ONLY research).

What is tested (all on 60m bars 2024-01..2026-11, ~80 Hyperliquid HIP-3 names, OOS 2024-07-01 onward in quarterly
walk-forward folds, next-bar fills, max 8 open positions, $1000 gross per position, $150 stop, funding 6.5%/3% a year):

  Costs     taker 4.5 bp + per-name slippage = max(3 bp, measured VWAP impact of a $500 order in the live HL book)
            per leg per side (data/hl_l2_snapshot.json). The Live rule is re-scored with the same costs.
  E (residual / eigenportfolio, Avellaneda & Lee 2010): each stock's hourly return is regressed on factor returns
            over a trailing window W (refit once a day): QQQ only, QQQ + SMH (ETF factors), or the top-3 rolling PCA
            eigenportfolios of the whole universe. The cumulative residual X is fitted as an AR(1)/OU process;
            s = (X - m) / sigma_eq. Trade only when the OU half-life < W/4 (fast mean reversion). Long the stock /
            short beta*QQQ when s < -z_in (and the reverse), exit when s is back inside +/-z_out; z stop 4, time stop
            6x half-life. All signals are ranked cross-sectionally by |s| (the strongest residuals take the 8 slots).
  Overlays  regime filters (bond: QQQ/TLT correlation < 0 like Live; calm: skip the top-20% QQQ volatility hours),
            cost-aware entry (expected reversion >= 2x round-trip cost), OU-optimal entry band (Bertram 2010:
            the z_in that maximises expected return per unit time after costs, per name and bar).
  GGR       Gatev-Goetzmann-Rouwenhorst distance pairs (6-month formation, top-N smallest SSD, open at 2 sigma,
            close at the crossing, hold at most one quarter).
  Nested    E is chosen per fold from the grid using only data before the fold (best training Sharpe, >= 20 trades);
            the picks are stitched out of sample. A fixed pre-registered Avellaneda-Lee setting is reported as well.
  ML        meta-label layer on E (Lopez de Prado): label = the rule's own triple-barrier outcome (target vs stop vs
            time) as win/loss; ensemble of gradient boosting + logistic + random forest, Platt-calibrated on the
            latest 20% of the training trades; purged walk-forward (train only on trades that EXITED >= 35 bars
            before the fold). Used as a gate (p >= 0.50 / 0.55 / 0.60) or a sizer (0.5x..1.5x).
DSR deflates by every trial in research so far plus every configuration evaluated here.
    python research/statarb_institutional.py  -> results/statarb_institutional.json, docs/statarb_institutional.md
"""
from __future__ import annotations

import itertools
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from numba import njit
from scipy.special import erfi

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import statarb_v2 as M  # noqa: E402
import statarb_winrate as W  # noqa: E402
from edge_search import dsr_sr0, psr  # noqa: E402
from spreadgrid import statarb2 as S  # noqa: E402
from spreadgrid import statarb_scan as SC  # noqa: E402

PRIOR_TRIALS = 36133            # 36,126 through the mid-frequency study + 7 model variants in the t85u ML retrain
GROSS, MAX_OPEN, USD_STOP, Z_STOP, TK = 1000.0, 8, 150.0, 4.0, 6
TAKER_BPS, MIN_SLIP_BPS, LIQ_GATE_BPS = 4.5, 3.0, 15.0
EVERY = 7                       # refit factor model once a trading day (7 hourly bars)
EMBARGO = 35
FUND = (M.COST["fund_long"], M.COST["fund_short"])
FACTORS = ("QQQ", "QQQ+SMH", "PCA3")
WINS = (280, 420)
Z_INS = (1.25, 1.5, 2.0)
Z_OUTS = (0.5, 0.75)
FILTS = ("none", "bond", "calm", "earn", "bond+earn")
COSTAWARE = (0.0, 2.0)
CANON = dict(factor="PCA3", W=420, z_in=1.25, z_out=0.5, filt="none", ca=0.0, bertram=False)   # A&L-like, fixed a priori
TRIALS: list[float] = []        # per-period Sharpe of every configuration evaluated here (for DSR)


# ------------------------------------------------------------------------------------------- costs
def liq_table():
    books = json.load(open(ROOT / "data/hl_l2_snapshot.json"))["books"]
    return {t: (b.get("impact500_bps") if b.get("impact500_bps") is not None else 50.0) for t, b in books.items()}


def cost_frac(sym, LIQ):
    return (TAKER_BPS + max(MIN_SLIP_BPS, LIQ.get(sym, 50.0))) * 1e-4


# ------------------------------------------------------------------------------------------- simulator
@njit(cache=True)
def simx(A, B, Z, allow, tmax, QA, QB, ty, start, end, ZIN, z_out, z_stop, cA, cB, f_long, f_short,
         usd_stop, max_open, MULT):
    """W.sim (level entry) with per-leg costs cA[k], cB[k], a per-bar entry band ZIN[t,k] and a size multiplier
    MULT[t,k] chosen at the decision bar. Exits: s back inside +/-z_out (1), z stop (2), time stop (3), $ stop (5)."""
    n, K = A.shape
    pnl = np.zeros((n, K))
    tr = np.zeros((n * K // 2 + 4, 8)); nt = 0
    side = np.zeros(K); qa = np.zeros(K); qb = np.zeros(K)
    t_in = np.zeros(K, np.int64); tm = np.zeros(K, np.int64); acc = np.zeros(K); ze = np.zeros(K)
    pend = np.zeros(K, np.int64); pend_t = np.zeros(K, np.int64); pend_r = np.zeros(K, np.int64)
    cool = np.zeros(K, np.bool_); order = np.zeros(K, np.int64)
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
                    c = cA[k] * abs(qa[k]) * A[t, k] + cB[k] * abs(qb[k]) * B[t, k]
                    pnl[t, k] -= c; acc[k] -= c
                    tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]; tr[nt, 4] = pend_r[k]
                    tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 7] = k; nt += 1
                    side[k] = 0; qa[k] = 0; qb[k] = 0
                elif side[k] == 0 and not last:
                    s = pend[k]; j = pend_t[k]
                    qa[k] = s * QA[j, k] * MULT[j, k]; qb[k] = -s * QB[j, k] * MULT[j, k]
                    if np.isfinite(qa[k]) and np.isfinite(qb[k]) and qa[k] != 0 and np.isfinite(A[t, k]) and np.isfinite(B[t, k]):
                        side[k] = s; t_in[k] = t; tm[k] = tmax[j, k]
                        c = cA[k] * abs(qa[k]) * A[t, k] + cB[k] * abs(qb[k]) * B[t, k]
                        acc[k] = -c; pnl[t, k] -= c
                    else:
                        qa[k] = 0; qb[k] = 0
                pend[k] = 0
            if last and side[k] != 0:
                c = cA[k] * abs(qa[k]) * A[t, k] + cB[k] * abs(qb[k]) * B[t, k]
                pnl[t, k] -= c; acc[k] -= c
                tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]; tr[nt, 4] = 4
                tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 7] = k; nt += 1
                side[k] = 0
            if side[k] != 0 or pend[k] != 0:
                nopen += 1
        if last:
            break
        for k in range(K):
            zt = Z[t, k]
            if not np.isfinite(zt):
                if side[k] != 0 and pend[k] == 0 and tm[k] > 0 and t - t_in[k] >= tm[k]:
                    pend[k] = 9; pend_t[k] = t; pend_r[k] = 3
                continue
            if cool[k] and abs(zt) < ZIN[t, k]:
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
        for k in range(K):
            order[k] = k
        for i in range(1, K):
            j = i
            while j > 0:
                za = Z[t, order[j]]; zb = Z[t, order[j - 1]]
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
            zi = ZIN[t, k]
            want = 1 if zt <= -zi else (-1 if zt >= zi else 0)
            if want == 0 or cool[k] or not allow[t, k]:
                continue
            if max_open > 0 and nopen >= max_open:
                continue
            pend[k] = want; pend_t[k] = t; ze[k] = zt
            nopen += 1
    return pnl, tr[:nt]


TCOLS = ["entry", "exit", "side", "pnl", "reason", "bars", "z_entry", "k"]


def run_sim(U, Z, allow, ZIN, z_out, start, end=None, mult=None, max_open=MAX_OPEN, z_stop=Z_STOP, tmax=None):
    D = M.D
    n, K = Z.shape
    ZIN = np.ascontiguousarray(np.broadcast_to(np.asarray(ZIN, float), (n, K)))
    mult = np.ones((n, K)) if mult is None else np.ascontiguousarray(mult)
    al = np.ascontiguousarray(allow.copy()); al[:start] = False
    pnl, tr = simx(U["A"], U["B"], np.ascontiguousarray(Z), al, U["tm"] if tmax is None else tmax, U["qa"], U["qb"],
                   D.ty, start - 1, D.n if end is None else end, ZIN, z_out, z_stop, U["cA"], U["cB"],
                   FUND[0], FUND[1], USD_STOP, max_open, mult)
    return pnl.sum(1), pd.DataFrame(tr, columns=TCOLS)


# ------------------------------------------------------------------------------------------- stats
def stats(p, T, a, b, n_trials=None, sr0=None):
    st = W.tstats(p, T, a, b)
    d, sr = st.pop("_d"), st.pop("_sr")
    if sr0 is not None:
        st["dsr"] = round(psr(d, sr0), 3)
    st["_sr"] = sr
    return st


def record_trial(p, a, b):
    d = M.D.daily(p, a, b)
    d = d[np.isin(np.arange(len(d)), np.unique(M.D.day[a:b] - M.D.day[a]))]
    TRIALS.append(float(d.mean() / d.std()) if d.std() > 0 else 0.0)


# ------------------------------------------------------------------------------------------- residual model
@njit(cache=True)
def _ols(X, y):
    XtX = X.T @ X
    for i in range(XtX.shape[0]):
        XtX[i, i] += 1e-12
    return np.linalg.solve(XtX, X.T @ y)


@njit(cache=True)
def resid_scores(R, iq, ism, trad, mode, Wn, every, npc):
    """Avellaneda-Lee s-scores. R: n x N log returns (nan = not listed / missing). mode 0 = QQQ, 1 = QQQ+SMH,
    2 = top-npc PCA eigenportfolios of the names valid in the window. Refit every `every` bars on the trailing Wn
    returns; between refits X is rolled forward with the fitted betas. Outputs n x N: s, half-life (bars),
    sigma_eq (log-return units), QQQ hedge beta, R^2, Dickey-Fuller t of the AR(1) on X."""
    n, N = R.shape
    Sx = np.full((n, N), np.nan); HL = np.full((n, N), np.nan); SG = np.full((n, N), np.nan)
    BQ = np.full((n, N), np.nan); R2 = np.full((n, N), np.nan); DF = np.full((n, N), np.nan)
    for t0 in range(Wn, n, every):
        a0 = t0 - Wn + 1
        win = R[a0:t0 + 1]
        t1 = min(t0 + every, n)
        fwd = R[t0 + 1:t1]
        ok = np.ones(N, np.bool_)
        for i in range(N):
            for u in range(Wn):
                if not np.isfinite(win[u, i]):
                    ok[i] = False
                    break
        if not ok[iq] or (mode == 1 and not ok[ism]):
            continue
        # factor returns in the window and forward
        if mode == 0:
            m = 1
        elif mode == 1:
            m = 2
        else:
            m = npc
        Fw = np.ones((Wn, m + 1)); Ff = np.ones((t1 - t0 - 1, m + 1))
        if mode <= 1:
            Fw[:, 1] = win[:, iq]
            for u in range(t1 - t0 - 1):
                Ff[u, 1] = fwd[u, iq] if np.isfinite(fwd[u, iq]) else 0.0
            if mode == 1:
                Fw[:, 2] = win[:, ism]
                for u in range(t1 - t0 - 1):
                    Ff[u, 2] = fwd[u, ism] if np.isfinite(fwd[u, ism]) else 0.0
        else:
            idx = np.where(ok)[0]
            V = len(idx)
            if V < 10:
                continue
            Zs = np.empty((Wn, V)); sd = np.empty(V)
            for j in range(V):
                c = win[:, idx[j]]
                mu = c.mean(); s_ = c.std()
                sd[j] = s_ if s_ > 0 else 1.0
                Zs[:, j] = (c - mu) / sd[j]
            C = (Zs.T @ Zs) / (Wn - 1)
            w, v = np.linalg.eigh(C)
            for f in range(m):
                vec = v[:, V - 1 - f] / sd
                Fw[:, f + 1] = win[:, idx] @ vec
                for u in range(t1 - t0 - 1):
                    acc = 0.0
                    for j in range(V):
                        x = fwd[u, idx[j]]
                        acc += vec[j] * (x if np.isfinite(x) else 0.0)
                    Ff[u, f + 1] = acc
        Xq = np.ones((Wn, 2)); Xq[:, 1] = win[:, iq]
        for i in range(N):
            if not trad[i] or not ok[i] or i == iq:
                continue
            y = win[:, i]
            co = _ols(Fw, y)
            e = y - Fw @ co
            sst = ((y - y.mean()) ** 2).sum()
            r2 = 1.0 - (e ** 2).sum() / sst if sst > 0 else 0.0
            X = np.cumsum(e)
            xa = X[:-1]; xb = X[1:]
            Xa = np.ones((Wn - 1, 2)); Xa[:, 1] = xa
            ab = _ols(Xa, xb)
            a_, b_ = ab[0], ab[1]
            if not (0.0 < b_ < 1.0):
                continue
            z = xb - (a_ + b_ * xa)
            vz = (z ** 2).sum() / (Wn - 3)
            sxx = ((xa - xa.mean()) ** 2).sum()
            se_b = math.sqrt(vz / sxx) if sxx > 0 else np.inf
            mm = a_ / (1.0 - b_)
            sg = math.sqrt(vz / (1.0 - b_ * b_))
            hl = math.log(2.0) / -math.log(b_)
            if mode == 0:
                bq = co[1]
            else:
                bq = _ols(Xq, y)[1]
            xc = X[-1]
            for u in range(t0, t1):
                if u > t0:
                    ru = R[u, i]
                    if np.isfinite(ru):
                        xc += ru - Ff[u - t0 - 1] @ co
                Sx[u, i] = (xc - mm) / sg; HL[u, i] = hl; SG[u, i] = sg; BQ[u, i] = bq; R2[u, i] = r2
                DF[u, i] = (b_ - 1.0) / se_b
    return Sx, HL, SG, BQ, R2, DF


# ------------------------------------------------------------------------------------------- universes
def prices():
    D = M.D
    return D.px.astype(float).ffill(limit=3)


def e_universe(LIQ):
    D = M.D
    U = json.load(open(ROOT / "config/perp_universe.json"))["map"]
    names = [c for c in D.px.columns if c in U]
    trad = [c for c in names if c not in SC.EXCLUDE and LIQ.get(c, 99) <= LIQ_GATE_BPS and D.px[c].notna().sum() > 1500]
    return names, trad


class EData:
    """Residual signals for one (factor, W) setting plus the tradable arrays for the E book."""

    def __init__(self, factor, Wn, LIQ, cache):
        D = M.D
        px = prices()
        names, trad = cache["names"], cache["trad"]
        P = px[names].to_numpy()
        R = np.diff(np.log(P), axis=0, prepend=np.nan)
        iq, ism = names.index("QQQ"), names.index("SMH")
        tmask = np.array([c in trad for c in names])
        mode = FACTORS.index(factor)
        Sx, HL, SG, BQ, R2, DF = resid_scores(np.ascontiguousarray(R), iq, ism, tmask, mode, Wn, EVERY, 3)
        cols = [names.index(c) for c in trad]
        self.keys = trad
        self.S, self.HL, self.SG, self.BQ = Sx[:, cols], HL[:, cols], SG[:, cols], BQ[:, cols]
        self.R2, self.DF = R2[:, cols], DF[:, cols]
        A = P[:, cols]
        Bq = np.repeat(P[:, [iq]], len(cols), axis=1)
        b = np.clip(np.nan_to_num(self.BQ, nan=1.0), 0.25, 4.0)
        self.U = dict(A=np.ascontiguousarray(A), B=np.ascontiguousarray(Bq),
                      qa=np.ascontiguousarray(GROSS / (1 + b) / A), qb=np.ascontiguousarray(b * GROSS / (1 + b) / Bq),
                      cA=np.array([cost_frac(c, LIQ) for c in trad]), cB=np.full(len(cols), cost_frac("QQQ", LIQ)),
                      tm=np.ascontiguousarray(np.clip(np.round(TK * np.nan_to_num(self.HL, nan=Wn / 8)), 5, Wn).astype(np.int64)))
        self.nA, self.nB = GROSS / (1 + b), b * GROSS / (1 + b)
        self.Wn = Wn
        self.no_earn = earnings_mask(trad)
        self.base_ok = np.isfinite(self.S) & (self.HL <= Wn / 4) & np.isfinite(A) & np.isfinite(Bq)

    def allow(self, c):
        D = M.D
        al = self.base_ok.copy()
        if "bond" in c["filt"]:
            al &= D.allow_bond[:, None]
        if c["filt"] == "calm":
            al &= D.allow_calm[:, None]
        if "earn" in c["filt"]:
            al &= self.no_earn
        if c["ca"] > 0:
            rt = 2 * (self.U["cA"][None, :] * self.nA + self.U["cB"][None, :] * self.nB)
            exp = np.maximum(np.abs(np.nan_to_num(self.S)) - c["z_out"], 0) * np.nan_to_num(self.SG) * self.nA
            al &= exp >= c["ca"] * rt
        return al

    def zin(self, c):
        if not c.get("bertram"):
            return c["z_in"]
        grid = np.arange(1.0, 3.01, 0.25)
        rt = 2 * (self.U["cA"][None, :] * self.nA + self.U["cB"][None, :] * self.nB)
        best = np.full(self.S.shape, -np.inf); zbest = np.full(self.S.shape, np.inf)
        sg = np.nan_to_num(self.SG)
        for g in grid:
            et = erfi(g / math.sqrt(2)) - erfi(c["z_out"] / math.sqrt(2))
            rate = ((g - c["z_out"]) * sg * self.nA - rt) / et
            upd = rate > best
            best = np.where(upd, rate, best); zbest = np.where(upd, g, zbest)
        return np.where(best > 0, zbest, np.inf)

    def run(self, c, start, end=None, extra_allow=None, mult=None, max_open=MAX_OPEN):
        al = self.allow(c)
        if extra_allow is not None:
            al &= extra_allow
        return run_sim(self.U, self.S, al, self.zin(c), c["z_out"], start, end, mult=mult, max_open=max_open)


def earnings_mask(keys, before=2, after=3):
    """False from `before` sessions before to `after` sessions after each scheduled earnings date (the calendar is
    known in advance, so this is causal). Earnings gaps are permanent jumps in the residual, not mean reversion."""
    D = M.D
    ev = pd.read_csv(ROOT / "data/universe/earnings.csv")
    days = D.idx.tz_convert("America/New_York").normalize().tz_localize(None)
    ud = pd.DatetimeIndex(sorted(set(days)))
    dpos = ud.get_indexer(days)
    ok = np.ones((D.n, len(keys)), bool)
    for j, k in enumerate(keys):
        for d, h in ev[ev.ticker == k][["date", "hour"]].itertuples(index=False):
            e = pd.Timestamp(d)
            i = int(ud.searchsorted(e))
            if i >= len(ud):
                continue
            if h is not None and np.isfinite(h) and h >= 16:   # after the close: the gap is the next session
                i += 1
            ok[(dpos >= i - before) & (dpos <= i + after), j] = False
    return ok


def e_grid():
    out = []
    for f, Wn, zo, fl, ca in itertools.product(FACTORS, WINS, Z_OUTS, FILTS, COSTAWARE):
        for zi in Z_INS:
            out.append(dict(factor=f, W=Wn, z_in=zi, z_out=zo, filt=fl, ca=ca, bertram=False))
        out.append(dict(factor=f, W=Wn, z_in=None, z_out=zo, filt=fl, ca=ca, bertram=True))
    return out


def label(c):
    zi = "Bertram" if c["bertram"] else f"z_in {c['z_in']}"
    return f"{c['factor']} W={c['W']} {zi} z_out {c['z_out']} {c['filt']}" + (f" cost>={c['ca']:g}x" if c["ca"] else "")


# ------------------------------------------------------------------------------------------- Live baseline
def live_baseline(LIQ):
    D = M.D
    U, keys = W.build_core_scan()
    U["tm3"] = np.ascontiguousarray(S.tmax_from_hl(U["hl"], 3, 70))
    c, co = W.BASE, M.COST
    al = U["al"].copy(); al[:D.oos0] = False
    pf, tf = W.sim(U["A"], U["B"], U["Z"], np.ascontiguousarray(al), U["tm3"], U["qa"], U["qb"], D.ty, D.oos0 - 1, D.n,
                   c["z_in"], c["z_out"], c["z_stop"], (co["taker_bps"] + co["slip_bps"]) * 1e-4, co["fund_long"],
                   co["fund_short"], c["usd_stop"], 8, 0, 0, 0.0, 0.0, 0.0)
    p_flat, T_flat = pf.sum(1), pd.DataFrame(tf, columns=W.TC)
    ua = dict(A=U["A"], B=U["B"], qa=U["qa"], qb=U["qb"], tm=U["tm3"],
              cA=np.array([cost_frac(k.split("/")[0], LIQ) for k in keys]),
              cB=np.array([cost_frac(k.split("/")[1], LIQ) for k in keys]))
    flat = (M.COST["taker_bps"] + M.COST["slip_bps"]) * 1e-4
    # sanity: the generic simulator reproduces the published Live engine exactly with flat costs
    uf = dict(ua, cA=np.full(len(keys), flat), cB=np.full(len(keys), flat))
    p_chk, T_chk = run_sim(uf, U["Z"], U["al"], W.BASE["z_in"], W.BASE["z_out"], D.oos0, z_stop=W.BASE["z_stop"])
    assert abs(p_chk.sum() - p_flat.sum()) < 1e-6 and len(T_chk) == len(T_flat), (p_chk.sum(), p_flat.sum())
    p_liq, T_liq = run_sim(ua, U["Z"], U["al"], W.BASE["z_in"], W.BASE["z_out"], D.oos0, z_stop=W.BASE["z_stop"])
    return dict(flat=(p_flat, T_flat), liq=(p_liq, T_liq), keys=keys)


# ------------------------------------------------------------------------------------------- nested E
def train_score(p, T, a, b):
    T = T[(T.entry >= a) & (T.entry < b)]
    if len(T) < 20:
        return -np.inf
    d = M.D.daily(p, a, b)
    d = d[np.isin(np.arange(len(d)), np.unique(M.D.day[a:b] - M.D.day[a]))]
    return float(d.mean() / d.std()) if d.std() > 0 else -np.inf


def nested(ED, grid, full):
    """per fold: best training Sharpe config (data before the fold only), traded in the fold, stitched."""
    D = M.D
    picks, pnl, Ts = [], np.zeros(D.n), []
    for fi, (a, b) in enumerate(D.folds):
        a0 = max(WINS) + EVERY
        sc = [train_score(*full[i], a0, a) for i in range(len(grid))]
        i = int(np.argmax(sc))
        if not np.isfinite(sc[i]):
            i = grid.index(CANON)
        c = grid[i]
        win = np.zeros(D.n, bool); win[a:b] = True
        p, T = ED[(c["factor"], c["W"])].run(c, a, extra_allow=win[:, None])
        pnl += p; Ts.append(T.assign(fold=fi, cfg=i))
        picks.append(dict(fold=fi, start=str(D.idx[a])[:10], cfg=label(c), is_sharpe=round(sc[i] * math.sqrt(252), 2)))
    return pnl, pd.concat(Ts, ignore_index=True), picks


# ------------------------------------------------------------------------------------------- GGR distance
def ggr(LIQ, trad, top):
    D = M.D
    px = prices()
    form = 882
    cols = {k: [] for k in ("A", "B", "Z", "al", "qa", "qb", "cA", "cB")}
    for a, b in D.folds:
        f0 = a - form
        if f0 < 0:
            continue
        ok = [c for c in trad if px[c].iloc[f0:a].notna().all()]
        L = {c: np.log(px[c].to_numpy()) - math.log(px[c].iloc[f0]) for c in ok}
        ssd = []
        for x, y in itertools.combinations(ok, 2):
            d = L[x][f0:a] - L[y][f0:a]
            ssd.append((float((d ** 2).sum()), x, y, float(d.std())))
        ssd.sort()
        for _, x, y, sd in ssd[:top]:
            A, B = px[x].ffill().to_numpy(), px[y].ffill().to_numpy()
            z = (L[x] - L[y]) / sd
            al = np.zeros(D.n, bool); al[a:b] = True
            z = z.copy(); z[:a] = np.nan; z[min(D.n, b + (b - a)):] = np.nan
            cols["A"].append(A); cols["B"].append(B); cols["Z"].append(z); cols["al"].append(al & np.isfinite(A) & np.isfinite(B))
            cols["qa"].append(GROSS / 2 / A); cols["qb"].append(GROSS / 2 / B)
            cols["cA"].append(cost_frac(x, LIQ)); cols["cB"].append(cost_frac(y, LIQ))
    U = {k: np.ascontiguousarray(np.column_stack(v)) for k, v in cols.items() if k not in ("cA", "cB")}
    U["cA"], U["cB"] = np.array(cols["cA"]), np.array(cols["cB"])
    U["tm"] = np.full(U["A"].shape, 455, np.int64)
    return run_sim(U, U["Z"], U["al"], 2.0, 0.0, D.oos0, z_stop=0.0)


# ------------------------------------------------------------------------------------------- ML meta-label
def market_features():
    D = M.D
    q = np.log(D.px.QQQ.astype(float).ffill())
    r = q.diff()
    rv = r.rolling(35, min_periods=20).std()
    rvp = rv.rolling(1764, min_periods=300).rank(pct=True)
    px = prices()
    R = np.log(px).diff()
    disp = R.std(axis=1).rolling(35, min_periods=10).mean()
    ny = D.idx.tz_convert("America/New_York")
    tlt = np.log(D.px.TLT.astype(float).ffill())
    bc = r.rolling(140, min_periods=70).corr(tlt.diff())
    return dict(qqq_rv=rv.to_numpy(), qqq_rv_pct=rvp.to_numpy(), qqq_ret35=q.diff(35).to_numpy(),
                qqq_ret140=q.diff(140).to_numpy(), disp35=disp.to_numpy(), hour=(ny.hour + ny.minute / 60).to_numpy(float),
                dow=ny.day_of_week.to_numpy(float), bond_corr=bc.to_numpy())


ML_FEATS = ["s", "abs_s", "side", "hl", "sigma_eq", "r2", "df_t", "beta_q", "ds3", "liq_bps",
            "qqq_rv", "qqq_rv_pct", "qqq_ret35", "qqq_ret140", "disp35", "hour", "dow", "bond_corr"]


def feat_rows(E, MF, LIQ, t, k):
    s = E.S[t, k]
    t3 = np.maximum(t - 3, 0)
    return np.column_stack([s, np.abs(s), -np.sign(s), E.HL[t, k], E.SG[t, k], E.R2[t, k], E.DF[t, k], E.BQ[t, k],
                            s - E.S[t3, k], np.array([LIQ.get(E.keys[j], 50.0) for j in k])] +
                           [MF[f][t] for f in ML_FEATS[10:]])


def ensemble_fit(X, y):
    from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    n = len(y); cut = int(n * 0.8)
    mk = [lambda: HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200, l2_regularization=1.0,
                                                 min_samples_leaf=20, random_state=0),
          lambda: make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(C=0.5, max_iter=500)),
          lambda: make_pipeline(SimpleImputer(strategy="median"),
                                RandomForestClassifier(n_estimators=200, min_samples_leaf=20, max_features=0.5,
                                                       random_state=0, n_jobs=1))]
    models = [m().fit(X[:cut], y[:cut]) for m in mk]
    raw = np.mean([m.predict_proba(X[cut:])[:, 1] for m in models], axis=0)
    lr = LogisticRegression(C=1e6, max_iter=500).fit(np.log(np.clip(raw, 1e-4, 1 - 1e-4) / (1 - np.clip(raw, 1e-4, 1 - 1e-4)))[:, None], y[cut:]) \
        if len(set(y[cut:])) == 2 else None

    def predict(Xn):
        p = np.mean([m.predict_proba(Xn)[:, 1] for m in models], axis=0)
        if lr is None:
            return p
        lo = np.log(np.clip(p, 1e-4, 1 - 1e-4) / (1 - np.clip(p, 1e-4, 1 - 1e-4)))
        return lr.predict_proba(lo[:, None])[:, 1]
    return predict


def ml_layer(ED, grid, picks_idx, MF, LIQ, variants):
    """For each fold: the fold's E config; candidate trades of that config with unlimited slots are the
    meta-label sample; train on trades that exited >= EMBARGO bars before the fold; predict every bar of the fold;
    trade the fold with the gate / sizer. Returns {variant: (pnl, trades)} and diagnostics."""
    D = M.D
    out = {v: [np.zeros(D.n), []] for v in variants}
    diag = []
    cand_cache = {}
    for fi, (a, b) in enumerate(D.folds):
        c = grid[picks_idx[fi]]
        E = ED[(c["factor"], c["W"])]
        if picks_idx[fi] not in cand_cache:
            _, Tc = E.run(c, max(WINS) + EVERY, max_open=0)
            cand_cache[picks_idx[fi]] = Tc
        Tc = cand_cache[picks_idx[fi]]
        tr = Tc[(Tc.exit < a - EMBARGO) & (Tc.reason != 4)]
        win = np.zeros(D.n, bool); win[a:b] = True
        if len(tr) < 60 or tr.pnl.gt(0).nunique() < 2:
            for v in variants:
                p, T = E.run(c, a, extra_allow=win[:, None])
                out[v][0] += p; out[v][1].append(T.assign(fold=fi))
            diag.append(dict(fold=fi, n_train=int(len(tr)), note="too few training trades: rules only"))
            continue
        tt = tr.entry.to_numpy(int) - 1; kk = tr.k.to_numpy(int)
        X = feat_rows(E, MF, LIQ, tt, kk); y = (tr.pnl.to_numpy() > 0).astype(int)
        order = np.argsort(tt); X, y = X[order], y[order]
        pred = ensemble_fit(X, y)
        base = float(y.mean())
        zmin = c["z_in"] if c["z_in"] else 1.0
        P = np.full(E.S.shape, np.nan)
        tb, kb = np.nonzero(win[:, None] & (np.abs(np.nan_to_num(E.S)) >= zmin))
        if len(tb):
            P[tb, kb] = pred(feat_rows(E, MF, LIQ, tb, kb))
        # OOS diagnostics on the fold's unconstrained candidate trades
        te = Tc[(Tc.entry >= a) & (Tc.entry < b)]
        if len(te):
            pe = P[te.entry.to_numpy(int) - 1, te.k.to_numpy(int)]
            ye = (te.pnl.to_numpy() > 0).astype(int)
            okp = np.isfinite(pe)
            from sklearn.metrics import roc_auc_score
            auc = float(roc_auc_score(ye[okp], pe[okp])) if okp.sum() > 10 and len(set(ye[okp])) == 2 else None
            diag.append(dict(fold=fi, n_train=int(len(y)), base_rate=round(base, 3), n_oos=int(okp.sum()),
                             oos_win=round(float(ye[okp].mean()), 3) if okp.any() else None,
                             auc=round(auc, 3) if auc is not None else None))
        for v in variants:
            if v.startswith("gate"):
                thr = float(v.split()[1])
                p, T = E.run(c, a, extra_allow=win[:, None] & (np.nan_to_num(P, nan=0.0) >= thr))
            else:
                mult = np.clip(np.nan_to_num(P, nan=base) / max(base, 1e-6), 0.5, 1.5)
                p, T = E.run(c, a, extra_allow=win[:, None], mult=mult)
            out[v][0] += p; out[v][1].append(T.assign(fold=fi))
    return {v: (x[0], pd.concat(x[1], ignore_index=True)) for v, x in out.items()}, diag


# ------------------------------------------------------------------------------------------- main
def main():
    t0 = time.time()
    M.D = D = M.Data()
    LIQ = liq_table()
    names, trad = e_universe(LIQ)
    print(f"{len(names)} names, {len(trad)} tradable E names (liquidity gate {LIQ_GATE_BPS} bp) [{time.time()-t0:.0f}s]", flush=True)
    a, b = D.oos0, D.n
    a12 = int(np.searchsorted(D.idx, pd.Timestamp("2025-12-01", tz="UTC")))

    live = live_baseline(LIQ)
    record_trial(live["flat"][0], a, b); record_trial(live["liq"][0], a, b)
    print(f"live baseline done [{time.time()-t0:.0f}s]", flush=True)

    cache = dict(names=names, trad=trad)
    ED = {(f, Wn): EData(f, Wn, LIQ, cache) for f in FACTORS for Wn in WINS}
    print(f"residual signals done [{time.time()-t0:.0f}s]", flush=True)
    grid = e_grid()
    full = []
    for c in grid:
        p, T = ED[(c["factor"], c["W"])].run(c, max(WINS) + EVERY)
        full.append((p, T)); record_trial(p, a, b)
    print(f"{len(grid)} E configs simulated [{time.time()-t0:.0f}s]", flush=True)

    p_nest, T_nest, picks = nested(ED, grid, full)
    picks_idx = [int(T_nest[T_nest.fold == f].cfg.iloc[0]) if (T_nest.fold == f).any() else None for f in range(len(D.folds))]
    # folds with no trades: recompute the pick index the same way nested() did
    for fi, (fa, fb) in enumerate(D.folds):
        if picks_idx[fi] is None:
            sc = [train_score(*full[i], max(WINS) + EVERY, fa) for i in range(len(grid))]
            i = int(np.argmax(sc)); picks_idx[fi] = i if np.isfinite(sc[i]) else grid.index(CANON)
    canon_i = grid.index(CANON)

    g20 = ggr(LIQ, trad, 20); g10 = ggr(LIQ, trad, 10)
    record_trial(g20[0], a, b); record_trial(g10[0], a, b)
    print(f"GGR done [{time.time()-t0:.0f}s]", flush=True)

    MF = market_features()
    variants = ["gate 0.50", "gate 0.55", "gate 0.60", "sizer"]
    ml, ml_diag = ml_layer(ED, grid, picks_idx, MF, LIQ, variants)
    for v in variants:
        record_trial(ml[v][0], a, b)
    print(f"ML layer done [{time.time()-t0:.0f}s]", flush=True)

    ov, _ = live_overlays(LIQ)
    for v in ov.values():
        record_trial(v[0], a, b)
    n_trials = PRIOR_TRIALS + len(TRIALS)
    sr0 = dsr_sr0(TRIALS, n_trials)
    best_full = int(np.argmax([train_score(p, T, a, b) for p, T in full]))
    rows = {
        "Live (published costs)": live["flat"], "Live (liquidity costs)": live["liq"],
        "E nested walk-forward": (p_nest, T_nest),
        "E fixed A&L (PCA3, W=420, 1.25/0.5)": full[canon_i],
        **{f"E nested + ML {v}": ml[v] for v in variants},
        **ov,
        "GGR distance top-20": g20, "GGR distance top-10": g10,
        f"E best in hindsight ({label(grid[best_full])}) - NOT a valid OOS result": full[best_full],
    }
    res = {"window": [str(D.idx[a]), str(D.idx[b - 1])], "last12": str(D.idx[a12]), "n_trials": n_trials,
           "trials_here": len(TRIALS), "sr0_per_day": sr0, "tradable": trad, "n_configs": len(grid),
           "picks": picks, "ml_diag": ml_diag, "rows": {}, "rows_12m": {}}
    for nm, (p, T) in rows.items():
        st = stats(p, T, a, b, sr0=sr0); st.pop("_sr")
        st12 = stats(p, T, a12, b, sr0=sr0); st12.pop("_sr")
        res["rows"][nm] = st; res["rows_12m"][nm] = st12
        print(f"{nm:70s} {st['trades']:4d} win {st['win_pct']:5.1f} net {st['net']:+9.2f} dd {st['max_dd']:8.2f} "
              f"pf {st['pf']} sh {st['sharpe']:5.2f} dsr {st['dsr']}", flush=True)
    # one-factor ablations on the fixed A&L setting (all OOS, every one is a counted trial)
    abl = {}
    for nm, ch in {"factor QQQ": dict(factor="QQQ"), "factor QQQ+SMH": dict(factor="QQQ+SMH"), "W=280": dict(W=280),
                   "z_in 1.5": dict(z_in=1.5), "z_in 2.0": dict(z_in=2.0), "z_out 0.75": dict(z_out=0.75),
                   "bond filter": dict(filt="bond"), "calm filter": dict(filt="calm"), "earnings filter": dict(filt="earn"),
                   "QQQ + earnings filter": dict(factor="QQQ", filt="earn"), "cost-aware 2x": dict(ca=2.0),
                   "Bertram band": dict(bertram=True, z_in=None)}.items():
        c = dict(CANON, **ch)
        st = stats(*full[grid.index(c)], a, b, sr0=sr0); st.pop("_sr")
        abl[nm] = st
    res["ablations"] = abl
    res["elapsed_s"] = round(time.time() - t0, 1)
    json.dump(M._clean(res), open(ROOT / "results/statarb_institutional.json", "w"), indent=1)
    # trades of the nested E and its fold picks, for the live book
    T_nest.to_csv(ROOT / "results/statarb_institutional_trades.csv", index=False)
    print(f"done {time.time()-t0:.0f}s, n_trials {n_trials}")



# ------------------------------------------------------------------------------------------- overlays on Live
def live_overlays(LIQ, sr0=None):
    """Institutional risk overlays applied to the unchanged Live signal (core+scan, same z rule):
    earnings blackout on either stock leg, a liquidity gate (no leg with $500 impact > 15 bp), the calm-vol regime.
    Each is a fixed, a-priori rule (one trial each)."""
    D = M.D
    U, keys = W.build_core_scan()
    U["tm3"] = np.ascontiguousarray(S.tmax_from_hl(U["hl"], 3, 70))
    ua = dict(A=U["A"], B=U["B"], qa=U["qa"], qb=U["qb"], tm=U["tm3"],
              cA=np.array([cost_frac(k.split("/")[0], LIQ) for k in keys]),
              cB=np.array([cost_frac(k.split("/")[1], LIQ) for k in keys]))
    legs_a = [k.split("/")[0] for k in keys]; legs_b = [k.split("/")[1] for k in keys]
    ea, eb = earnings_mask(legs_a), earnings_mask(legs_b)
    ea1, eb1 = earnings_mask(legs_a, 1, 1), earnings_mask(legs_b, 1, 1)
    liq_ok = np.array([LIQ.get(x, 99) <= LIQ_GATE_BPS and LIQ.get(y, 99) <= LIQ_GATE_BPS for x, y in zip(legs_a, legs_b)])
    masks = {"Live + earnings blackout (-2/+3 sessions)": ea & eb, "Live + earnings blackout (-1/+1)": ea1 & eb1,
             "Live + liquidity gate (15 bp)": np.broadcast_to(liq_ok, U["al"].shape),
             "Live + calm-vol regime": np.broadcast_to(D.allow_calm[:, None], U["al"].shape),
             "Live + earnings (-2/+3) + liquidity gate": ea & eb & liq_ok[None, :]}
    out = {}
    for nm, mk in masks.items():
        out[nm] = run_sim(ua, U["Z"], U["al"] & mk, W.BASE["z_in"], W.BASE["z_out"], D.oos0, z_stop=W.BASE["z_stop"])
    return out, keys


if __name__ == "__main__":
    main()
