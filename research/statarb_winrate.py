"""Can rule changes lift the stat-arb win rate from ~58% to 70-80% without a worse max drawdown? (research only)

Same OOS setup as the live rule (60m bars, OOS 2024-07-01..2026-11-27, taker 4.5 bp + slip 3 bp per leg per
side, funding, next-bar fills, max 8 open pairs, $150 stop). Universes: core17 and core+scan (live paper engine).
Families (each one-factor-at-a-time vs the live rule, then a combined grid):
  exit   z_out 0.75 / 1.0 / 1.25; partial take-profit (half at |z| 1.0 or 1.25, rest at 0.5)
  entry  z_in 2.25 / 2.5 / 3
  rev    reversal confirmation: cross back inside the band after exceeding it; |z| falling 1 / 2 bars
  filt   quality filters (2 pre-set levels each): half-life range, spread-vol regime, QQQ trend, beta stability,
         Engle-Granger p-value, Hurst exponent
  tgt    small fixed $ target per trade: $10 / $20 / $30 / $50
  hiwr   deliberately high-win-rate shapes: tiny $ target $3-$10 with no z stop / no or $150 stop, 6x time stop
  stop   z stop 3.5 / 4 / 5 / none x $ stop 100 / 150 / 250 / none x time stop 3x / 6x half-life
  ml     meta-label (LightGBM, purged walk-forward, same as research/statarb_ml.py) probability gate at
         thresholds chosen for precision
  combo  z_in x z_out x $ target x z stop x $ stop x entry x filter
Selection: NESTED walk-forward per quarterly fold - pick, on data before the fold only, the highest-win-rate
candidate whose training net >= 75% and training max DD no worse than the live rule's on the same training
window (else keep the live rule); stitch the picks out of sample. DSR deflates by every trial run in research
so far (34,620) + every candidate here.   -> results/statarb_winrate.json"""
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

PRIOR_TRIALS = 34620
BASE = dict(z_in=2.0, z_out=0.5, z_stop=4.0, usd_stop=150.0, tk=3, entry=0, nturn=0, tp_z=0.0, tp_frac=0.0,
            target=0.0, filt="none", ml=0.0)
TRAIN0 = 450


@njit(cache=True)
def sim(A, B, Z, allow, tmax, QA, QB, ty, start, end, z_in, z_out, z_stop, cost, f_long, f_short,
        usd_stop, max_open, mode, nturn, tp_z, tp_frac, target):
    n, K = A.shape
    pnl = np.zeros((n, K))
    tr = np.zeros((n * K // 2 + 4, 13)); nt = 0
    side = np.zeros(K); qa = np.zeros(K); qb = np.zeros(K)
    t_in = np.zeros(K, np.int64); tm = np.zeros(K, np.int64); acc = np.zeros(K); ze = np.zeros(K)
    pend = np.zeros(K, np.int64); pend_t = np.zeros(K, np.int64); pend_r = np.zeros(K, np.int64)
    cool = np.zeros(K, np.bool_); armed = np.zeros(K); part = np.zeros(K, np.bool_); order = np.zeros(K, np.int64)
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
                if pend[k] == 8:                           # partial take-profit fill
                    fa = tp_frac
                    c = cost * fa * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                    pnl[t, k] -= c; acc[k] -= c
                    qa[k] *= 1 - fa; qb[k] *= 1 - fa; part[k] = True
                elif pend[k] == 9:
                    c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                    pnl[t, k] -= c; acc[k] -= c
                    tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]; tr[nt, 4] = pend_r[k]
                    tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 11] = k; tr[nt, 12] = part[k]; nt += 1
                    side[k] = 0; qa[k] = 0; qb[k] = 0
                elif side[k] == 0 and not last:
                    s = pend[k]; j = pend_t[k]
                    qa[k] = s * QA[j, k]; qb[k] = -s * QB[j, k]
                    if np.isfinite(qa[k]) and np.isfinite(qb[k]) and qa[k] != 0:
                        side[k] = s; t_in[k] = t; tm[k] = tmax[j, k]; part[k] = False
                        c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                        acc[k] = -c; pnl[t, k] -= c
                    else:
                        qa[k] = 0; qb[k] = 0
                pend[k] = 0
            if last and side[k] != 0:
                c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                pnl[t, k] -= c; acc[k] -= c
                tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]; tr[nt, 4] = 4
                tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 11] = k; tr[nt, 12] = part[k]; nt += 1
                side[k] = 0
            if side[k] != 0 or (pend[k] != 0 and pend[k] < 8):
                nopen += 1
        if last:
            break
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
                elif target > 0 and acc[k] >= target:
                    r = 7
                elif tm[k] > 0 and t - t_in[k] >= tm[k]:
                    r = 3
                if r:
                    pend[k] = 9; pend_t[k] = t; pend_r[k] = r
                    if r == 2 or r == 5:
                        cool[k] = True
                elif tp_frac > 0 and not part[k] and ((side[k] == 1 and zt >= -tp_z) or (side[k] == -1 and zt <= tp_z)):
                    pend[k] = 8; pend_t[k] = t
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
            want = 0
            if mode == 0:
                want = 1 if zt <= -z_in else (-1 if zt >= z_in else 0)
            elif mode == 1:                                # cross back inside the band after exceeding it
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
            else:                                          # beyond the band and |z| falling for nturn bars
                if abs(zt) >= z_in and abs(zt) < (z_stop if z_stop > 0 else 1e9) and t > nturn:
                    ok = True
                    for q in range(nturn):
                        a0 = Z[t - q, k]; a1 = Z[t - q - 1, k]
                        if not (np.isfinite(a0) and np.isfinite(a1) and abs(a0) < abs(a1) and a0 * a1 > 0):
                            ok = False
                    if ok:
                        want = 1 if zt < 0 else -1
            if want == 0 or cool[k] or not allow[t, k]:
                continue
            if max_open > 0 and nopen >= max_open:
                continue
            pend[k] = want; pend_t[k] = t; ze[k] = zt; armed[k] = 0
            nopen += 1
    return pnl, tr[:nt]


TC = ["entry", "exit", "side", "pnl", "reason", "bars", "z_entry", "x7", "x8", "x9", "x10", "k", "partial"]


# ----------------------------------------------------------------------------------- universes + features
def _feat_job(args):
    key, x, y, beta = args
    n = len(x)
    cp, hu = np.full(n, np.nan), np.full(n, np.nan)
    lc, lh = np.nan, np.nan
    for t in range(900, n, 7):
        xs, ys = x[t - 899:t + 1], y[t - 899:t + 1]
        m = np.isfinite(xs) & np.isfinite(ys)
        if m.sum() > 200:
            eg = S.engle_granger(xs[m], ys[m])
            lc = eg["p"]
            lh = S.hurst(eg["resid"], 100) if len(eg["resid"]) else np.nan
        cp[t:t + 7], hu[t:t + 7] = lc, lh
    return key, cp, hu


def add_features(U, keys, pool):
    D = M.D
    n = D.n
    lq = np.log(D.leg("QQQ"))
    qtr = np.full(n, np.nan); qtr[70:] = lq[70:] - lq[:-70]
    F = {"svol": [], "bstd": [], "cp": [], "hu": []}
    jobs = []
    for j, k in enumerate(keys):
        x, y, b = np.log(U["A"][:, j]), np.log(U["B"][:, j]), U["beta"][:, j]
        ds = pd.Series(np.diff(x - b * y, prepend=np.nan))
        v35 = ds.rolling(35, min_periods=20).std()
        F["svol"].append((v35 / v35.rolling(450, min_periods=200).median()).to_numpy())
        F["bstd"].append(pd.Series(b).rolling(35, min_periods=20).std().to_numpy())
        jobs.append((k, x, y, b))
    res = dict((k, (c, h)) for k, c, h in pool.imap(_feat_job, jobs))
    F["cp"] = [res[k][0] for k in keys]; F["hu"] = [res[k][1] for k in keys]
    for f in F:
        U[f] = np.column_stack(F[f])
    U["qtr"] = np.repeat(qtr[:, None], len(keys), 1)
    # beta stability: per pair, below its own pre-OOS 75th percentile (causal: pre-OOS window only)
    q75 = np.nanpercentile(U["bstd"][TRAIN0:D.oos0], 75, axis=0)
    q50 = np.nanpercentile(U["bstd"][TRAIN0:D.oos0], 50, axis=0)
    U["bstd_q"] = (np.where(np.isfinite(q75), q75, np.inf), np.where(np.isfinite(q50), q50, np.inf))


def filt_mask(U, name):
    hl = U["hl"]
    with np.errstate(invalid="ignore"):
        F = {"none": np.ones_like(U["al"]),
             "hl_5_70": (hl >= 5) & (hl <= 70), "hl_5_140": (hl >= 5) & (hl <= 140),
             "svol_1.5": ~(U["svol"] > 1.5), "svol_1.2": ~(U["svol"] > 1.2),
             "qqq_6pct": ~(np.abs(U["qtr"]) > 0.06), "qqq_4pct": ~(np.abs(U["qtr"]) > 0.04),
             "bstab_q75": ~(U["bstd"] > U["bstd_q"][0]), "bstab_q50": ~(U["bstd"] > U["bstd_q"][1]),
             "coint_0.2": U["cp"] < 0.2, "coint_0.05": U["cp"] < 0.05,
             "hurst_0.5": U["hu"] < 0.5, "hurst_0.45": U["hu"] < 0.45}
    return F[name]


def _pack(cols):
    return {k: np.ascontiguousarray(np.column_stack(x)) for k, x in cols.items()}


def build_core():
    v = M.START_RULE
    cols = {k: [] for k in ("A", "B", "Z", "al", "hl", "qa", "qb", "beta")}
    pairs = M.universe("qqq")
    for p in pairs:
        A, B, sig, hl, allow, mode, vs = M.pair_inputs(p, "shares")
        bb, z = sig[(v["beta"], v["L"])]
        qa, qb = M.size_arrays(A, B, bb, mode, vs)
        for k, x in zip(cols, (A, B, z, allow[v["filt"]], hl[v["beta"]], qa, qb, bb)):
            cols[k].append(x)
    U = _pack(cols)
    U["al_train"] = U["al"].copy()
    return U, [M.pid(p) for p in pairs]


def build_core_scan():
    D = M.D
    syms, _ = SB.liquid_universe(D.px)
    LP = {s: np.log(D.px[s].astype(float).ffill(limit=3).to_numpy()) for s in syms}
    SB._G.update(LP=LP, rules=SC.RULES)
    times = list(range(D.oos0, D.n, SB.EVERY))
    with mp.get_context("fork").Pool(7) as pool:
        scans = dict(pool.imap_unordered(SB._scan_job, times, chunksize=4))
    core = {M.pid(p) for p in M.universe("qqq")}
    active, mask = {k: dict(a=k.split("/")[0], b="QQQ") for k in core}, {}
    for i, t in enumerate(times):
        t1 = times[i + 1] if i + 1 < len(times) else D.n
        lp = {s: LP[s][t - SC.RULES["win"]:t] for s in LP}
        active, _, _ = SC.update_active(active, scans[t], lp, core)
        for k in active:
            mask.setdefault(k, np.zeros(D.n, bool))[t:t1] = True
    keys = sorted(mask)
    v = M.START_RULE
    cols = {k: [] for k in ("A", "B", "Z", "al", "hl", "qa", "qb", "beta", "al_train")}
    for k in keys:
        a, b = k.split("/")
        A = D.px[a].astype(float).ffill().to_numpy(); B = D.px[b].astype(float).ffill().to_numpy()
        x, y = np.log(A), np.log(B)
        beta = S.BETA_FN[v["beta"]](x, y, S.BETA_W[v["beta"]])
        z = S.zscore(x, y, beta, v["L"])
        hl = S.rolling_half_life(x, y, beta)
        qa, qb = S.shares_for("shares" if b == "QQQ" else "dollar", A, B, beta, 1000.0)
        fin = D.allow_bond & np.isfinite(A) & np.isfinite(B)
        al = mask[k] & fin
        alt = al.copy()
        if k in core:                       # pre-OOS training: the core pairs are always on the list
            alt[:D.oos0] = fin[:D.oos0]
        for c, arr in zip(cols, (A, B, z, al, hl, qa, qb, beta, alt)):
            cols[c].append(arr)
    return _pack(cols), keys


# ----------------------------------------------------------------------------------- ML gate
def ml_gate(U, keys, pool):
    """p(target hit) at each rule signal, from LightGBM/HGB trained purged walk-forward (as statarb_ml.py)
    on per-pair simulated signals of ALL v2 pairs. Returns an (n, K) array of OOS probabilities at signal bars
    (NaN elsewhere) and the per-fold training base rates."""
    import statarb_ml as SM
    from spreadgrid import statarb_ml as ML
    D = M.D
    SM._G.clear()
    pairs = list({tuple(p) for p in D.pairs} | {tuple(k.split("/")) for k in keys})
    rows = [r for rr in pool.map(SM._pair_trades, pairs) for r in rr]
    df = pd.DataFrame(rows).sort_values("entry").reset_index(drop=True)
    X = ML.matrix(df.to_dict("records"))
    mk = SM.models()
    name = "lgbm" if "lgbm" in mk else "hgb"
    P = np.full(U["A"].shape, np.nan)
    kidx = {k: j for j, k in enumerate(keys)}
    trn_p = []
    for a, b in [(TRAIN0 + 400, M.D.oos0)] + list(D.folds):
        tr = df.exit.to_numpy() < a - SM.EMBARGO
        te = (df.entry.to_numpy() >= a) & (df.entry.to_numpy() < b)
        if tr.sum() < 150 or te.sum() == 0:
            continue
        m = mk[name]().fit(X[tr], df.y[tr])
        p = m.predict_proba(X[te])[:, 1]
        for (pair, e), pp in zip(df.loc[te, ["pair", "entry"]].itertuples(index=False), p):
            if pair in kidx:
                P[int(e) - 1, kidx[pair]] = pp
        trn_p.append(float(df.y[tr].mean()))
    return P, name, len(df)


_MLC: dict = {}


def ml_mask(U, thr):
    """block a signal whose OOS probability < thr for the WHOLE episode (while z stays beyond the band on the
    same side), so a blocked level entry cannot simply fill a bar later. No probability -> allowed."""
    key = (id(U), thr)
    if key not in _MLC:
        _MLC[key] = _ml_block(U["P"], U["Z"], thr, BASE["z_in"])
    return _MLC[key]


@njit(cache=True)
def _ml_block(P, Z, thr, z_in):
    n, K = P.shape
    ok = np.ones((n, K), np.bool_)
    for k in range(K):
        bs = 0.0
        for t in range(n):
            z = Z[t, k]
            if bs != 0 and not (np.isfinite(z) and z * bs > 0 and abs(z) >= z_in):
                bs = 0.0
            if np.isfinite(P[t, k]) and P[t, k] < thr and np.isfinite(z):
                bs = 1.0 if z > 0 else -1.0
            if bs != 0:
                ok[t, k] = False
    return ok


# ----------------------------------------------------------------------------------- runs
def run(U, c, start, train=False):
    D = M.D
    al = (U["al_train"] if train else U["al"]) & filt_mask(U, c["filt"])
    if c["ml"] > 0:
        al = al & ml_mask(U, c["ml"])
    al = al.copy(); al[:start] = False
    tm = U[f"tm{c['tk']}"]
    co = M.COST
    pnl, tr = sim(U["A"], U["B"], U["Z"], np.ascontiguousarray(al), tm, U["qa"], U["qb"], D.ty, start - 1, D.n,
                  c["z_in"], c["z_out"], c["z_stop"], (co["taker_bps"] + co["slip_bps"]) * 1e-4, co["fund_long"],
                  co["fund_short"], c["usd_stop"], 8, c["entry"], c["nturn"], c["tp_z"], c["tp_frac"], c["target"])
    return pnl.sum(1), pd.DataFrame(tr, columns=TC)


def tstats(p, T, a, b, sr0=None):
    """stats of bar pnl p over [a, b) and trades ENTERED in [a, b)."""
    D = M.D
    T = T[(T.entry >= a) & (T.entry < b)]
    d = D.daily(p, a, b)
    d = d[np.isin(np.arange(len(d)), np.unique(D.day[a:b] - D.day[a]))]
    sr = float(d.mean() / d.std()) if d.std() > 0 else 0.0
    w, l = T.pnl[T.pnl > 0], T.pnl[T.pnl <= 0]
    n = len(T)
    out = dict(trades=n, net=round(float(p[a:b].sum()), 2), max_dd=round(S.max_drawdown(p[a:b]), 2),
               win_pct=round(100 * len(w) / n, 1) if n else 0.0,
               pf=round(float(w.sum() / -l.sum()), 2) if len(l) and l.sum() < 0 else None,
               avg_win=round(float(w.mean()), 2) if len(w) else 0.0, avg_loss=round(float(l.mean()), 2) if len(l) else 0.0,
               exp_trade=round(float(T.pnl.mean()), 2) if n else 0.0,
               payoff=round(float(w.mean() / -l.mean()), 2) if len(w) and len(l) and l.mean() < 0 else None,
               sharpe=round(sr * math.sqrt(M.ANN), 2), _sr=sr, _d=d)
    if sr0 is not None:
        out["dsr"] = round(psr(d, sr0), 3)
    return out


def candidates(has_ml):
    C = {"base": [dict(BASE)]}
    C["exit"] = [dict(BASE, z_out=z) for z in (0.75, 1.0, 1.25)] + \
                [dict(BASE, tp_z=z, tp_frac=0.5) for z in (1.0, 1.25)]
    C["entry"] = [dict(BASE, z_in=z) for z in (2.25, 2.5, 3.0)]
    C["rev"] = [dict(BASE, entry=1)] + [dict(BASE, entry=2, nturn=n) for n in (1, 2)]
    C["filt"] = [dict(BASE, filt=f) for f in ("hl_5_70", "hl_5_140", "svol_1.5", "svol_1.2", "qqq_6pct", "qqq_4pct",
                                              "bstab_q75", "bstab_q50", "coint_0.2", "coint_0.05", "hurst_0.5", "hurst_0.45")]
    C["tgt"] = [dict(BASE, target=x) for x in (10.0, 20.0, 30.0, 50.0)]
    C["stop"] = [dict(BASE, z_stop=zs, usd_stop=us, tk=tk) for zs in (3.5, 4.0, 5.0, 0.0) for us in (100.0, 150.0, 250.0, 0.0)
                 for tk in (3, 6) if not (zs == 4.0 and us == 150.0 and tk == 3)]
    C["hiwr"] = [dict(BASE, target=tg, z_stop=zs, usd_stop=us, tk=tk) for tg in (3.0, 5.0, 8.0, 10.0)
                 for zs, us, tk in ((0.0, 0.0, 6), (0.0, 150.0, 6), (4.0, 150.0, 6))]
    if has_ml:
        C["ml"] = [dict(BASE, ml=t) for t in (0.5, 0.6, 0.7, 0.8)]
    C["combo"] = [dict(BASE, z_in=zi, z_out=zo, target=tg, z_stop=zs, usd_stop=us, entry=en, filt=f)
                  for zi, zo, tg, zs, us, en, f in itertools.product((2.0, 2.5), (0.5, 1.0, 1.25), (0.0, 20.0, 40.0),
                                                                     (4.0, 0.0), (150.0, 300.0), (0, 1),
                                                                     ("none", "svol_1.5", "coint_0.2"))]
    return C


def label(c):
    d = {k: v for k, v in c.items() if v != BASE[k]}
    return ", ".join(f"{k}={v}" for k, v in d.items()) or "live rule"


def main():
    t0 = time.time()
    M.D = D = M.Data()
    fam = json.load(open(ROOT / "results/statarb_v2.json"))["families"]
    fam_sr = [f["sharpe"] / np.sqrt(M.ANN) for f in fam]
    out = {"setup": __doc__, "universes": {}}
    Us = {"core17": build_core(), "core+scan": build_core_scan()}
    with mp.get_context("fork").Pool(7) as pool:
        for nm, (U, keys) in Us.items():
            for tk in (3, 6):
                U[f"tm{tk}"] = np.ascontiguousarray(S.tmax_from_hl(U["hl"], tk, 70))
            add_features(U, keys, pool)
            print(nm, len(keys), "pairs, features", f"{time.time() - t0:.0f}s", flush=True)
        try:
            P, mlname, nml = ml_gate(Us["core+scan"][0], Us["core+scan"][1], pool)
            Us["core+scan"][0]["P"] = P
            kk = {k: j for j, k in enumerate(Us["core+scan"][1])}
            Us["core17"][0]["P"] = np.column_stack([P[:, kk[k]] for k in Us["core17"][1]])
            has_ml = True
            out["ml"] = dict(model=mlname, samples=nml)
        except Exception as e:  # noqa: BLE001
            print("ML gate skipped:", e); has_ml = False
        print("ml", f"{time.time() - t0:.0f}s", flush=True)
    C = candidates(has_ml)
    allc = [(f, c) for f, cs in C.items() for c in cs]
    n_trials = PRIOR_TRIALS + 2 * (len(allc) + len(C))     # + one nested pick per family
    out["n_trials"] = n_trials
    for nm, (U, keys) in Us.items():
        rows, srs, full = [], [], []
        for fname, c in allc:
            p, T = run(U, c, D.oos0)                       # fixed variant, OOS only (like the published baseline)
            st = tstats(p, T, D.oos0, D.n)
            pf_, Tf = run(U, c, TRAIN0, train=True)        # full history for nested walk-forward selection
            full.append((pf_, Tf))
            srs.append(st["_sr"])
            rows.append(dict(family=fname, rule=label(c), cfg=c, **st))
        sr0 = dsr_sr0(fam_sr + srs, n_trials)
        for r in rows:
            r["dsr"] = round(psr(r.pop("_d"), sr0), 3); r.pop("_sr")
        base = rows[0]
        # nested walk-forward: per family (and over everything), choose on pre-fold data only
        nested = {}
        bp, bT = full[0]
        for fname in list(C) + ["all"]:
            if fname == "base":
                continue
            idx = [i for i, (f, _) in enumerate(allc) if fname == "all" or f == fname] + [0]
            p_st = np.zeros(D.n); T_st, picks = [], []
            for a, b in D.folds:
                tb = tstats(bp, bT, TRAIN0, a)
                best, bw = 0, tb["win_pct"]
                for i in idx:
                    ti = tstats(full[i][0], full[i][1], TRAIN0, a)
                    if ti["net"] >= 0.75 * tb["net"] and ti["max_dd"] >= tb["max_dd"] and ti["trades"] >= 30 and ti["win_pct"] > bw:
                        best, bw = i, ti["win_pct"]
                pf_, Tf = full[best]
                p_st[a:b] = pf_[a:b]
                T_st.append(Tf[(Tf.entry >= a) & (Tf.entry < b)])
                picks.append(rows[best]["rule"])
            st = tstats(p_st, pd.concat(T_st), D.oos0, D.n, sr0)
            st.pop("_d"); st.pop("_sr")
            nested[fname] = dict(**st, picks=picks)
        out["universes"][nm] = dict(pairs=len(keys), baseline={k: base[k] for k in base if k != "cfg"}, rows=rows,
                                    nested=nested)
        print(nm, "done", f"{time.time() - t0:.0f}s", flush=True)
        df = pd.DataFrame(rows)
        print(df[["family", "rule", "win_pct", "net", "max_dd", "pf", "avg_win", "avg_loss", "exp_trade", "trades", "sharpe", "dsr"]]
              .sort_values("win_pct", ascending=False).head(25).to_string())
        for k, v in nested.items():
            print("nested", k, {kk: v[kk] for kk in ("win_pct", "net", "max_dd", "pf", "trades", "sharpe", "dsr")})
    json.dump(M._clean(out), open(ROOT / "results/statarb_winrate.json", "w"), indent=1, default=str)
    print(f"done {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
