"""Optimize the revert pair grid for return / mark-to-market drawdown (Calmar-like), out of sample.

User design (baseline, card t41s3): follow-the-price ladder (3 entries per side re-centred every bar,
step % of QQQ), fixed $ target per pair on the combined pair P&L, HOLD (no stop), 1 ticker share : 1 QQQ
share, max 8 open pairs per side; step x $target picked per fold from a 3x3 grid.

Levers (user t48u / t49u: any base rule may change if OOS improves):
  spacing     step % of QQQ (fixed at start)  |  volatility-scaled: d = c x ATR(QQQ) every bar
  target      fixed $ per pair                |  multiple of the spacing (m x d x ticker shares)
  tighten     target x max(0.25, 1 - a x (open on that side - 1) / K) when inventory is high
  cap         K open pairs per side; optional close-oldest when the cap is hit
  entries     resting entries per side (3 user, 1)
  exits       time stop (bars), max open loss per pair (x target), step stop (QQQ moved N steps against)
  trend       no new entries against a strong QQQ trend: (EMA20/EMA100 - 1) beyond m x step
  bonds       new entries only while the trailing QQQ-TLT correlation < 0 (TLT never traded)
  sizing      ticker shares (1, 2) and QQQ hedge (1 share, or dollar-beta neutral beta$ shares)

Nested walk-forward: each outer fold picks one config on data strictly before the fold by in-sample
return / |MTM max DD| (>= 10 closed trades), then trades it on the fold starting flat; positions open at
the fold end are marked (stuck P&L). Two selection modes: pooled (one config for all pairs, ranked on the
summed pair equity: fewer degrees of freedom) and per-pair. DSR deflates each pair's OOS Sharpe by the
number of configs tried and the variance of their full-sample Sharpes. Leave-one-out: each lever of
the picked configs is reset to the user's value and the OOS run repeated, to show what each lever adds.

    python research/revert_optimize.py [60m daily 1000T_long]
      -> results/revert_optimize.json, results/revert_optimize_pairs.csv, docs/revert_optimize_report.md
"""
from __future__ import annotations

import json
import math
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
from numba import njit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
from edge_search import dsr_sr0, psr  # noqa: E402
from grid_search import COSTS, Panel  # noqa: E402
from revert_follow_search import bond_filter  # noqa: E402
from grid_search import daily_series  # noqa: E402
from revert_grid_search import EDGE, TICKERS, dollar_beta  # noqa: E402

TK = (COSTS.fee_bps + COSTS.slippage_bps) * 1e-4
# params vector layout
F = ["step", "volc", "target", "tmult", "alpha", "K", "nent", "ns", "hmode", "oldest", "tstop", "lmult", "nstop",
     "trm", "bond"]
IX = {k: i for i, k in enumerate(F)}
USER = dict(volc=0.0, tmult=0.0, alpha=0.0, K=8, nent=3, ns=1, hmode=0, oldest=0, tstop=0, lmult=0.0, nstop=0,
            trm=0.0, bond=0)
GRID = {
    "60m": dict(step=(0.005, 0.01, 0.02, 0.03), target=(4.0, 8.0, 16.0, 32.0), volc=(1.5, 3.0, 6.0),
                tstop=(35, 140, 420), ustep=(0.005, 0.01, 0.02), utarget=(4.0, 8.0, 16.0)),
    "1000T_long": dict(step=(0.0025, 0.005, 0.01, 0.02), target=(2.0, 4.0, 8.0, 16.0), volc=(2.0, 4.0, 8.0),
                       tstop=(50, 200, 600), ustep=(0.0025, 0.005, 0.01), utarget=(2.0, 4.0, 8.0)),
    "daily": dict(step=(0.01, 0.02, 0.04, 0.06), target=(8.0, 16.0, 32.0, 64.0), volc=(0.5, 1.0, 2.0),
                  tstop=(10, 40, 120), ustep=(0.01, 0.02, 0.04), utarget=(8.0, 16.0, 32.0)),
}
LEVERS = {"spacing": ["volc"], "target type": ["tmult"], "tighten": ["alpha"], "cap": ["K"], "close oldest": ["oldest"],
          "entries": ["nent"], "time stop": ["tstop"], "loss stop": ["lmult"], "step stop": ["nstop"],
          "trend filter": ["trm"], "bond filter": ["bond"], "sizing": ["ns", "hmode"]}
N_RANDOM = 500
SEED = 7


@njit(cache=True)
def follow_x(P, Q, ATR, TR, BD, allow, a0, a1, prm, tk, fl, fs):
    step, volc, target, tmult, alpha = prm[0], prm[1], prm[2], prm[3], prm[4]
    K, nent, ns, hmode, oldest = int(prm[5]), int(prm[6]), prm[7], int(prm[8]), int(prm[9])
    tstop, lmult, nstop, trm, usebond = int(prm[10]), prm[11], prm[12], prm[13], int(prm[14])
    n = len(Q)
    pnl = np.zeros(n); nopen = np.zeros(n); unrl = np.zeros(n)
    MX = 2 * K + 2
    st = np.zeros(MX); sq = np.zeros(MX); pe = np.zeros(MX); qe = np.zeros(MX); tp = np.zeros(MX)
    et = np.zeros(MX, np.int64); dr = np.zeros(MX); dd_ = np.zeros(MX); tg = np.zeros(MX)
    nl = 0
    T = np.zeros((20000, 6)); nt = 0
    d0 = 0.0; gp = np.nan
    for t in range(a0, a1 + 1):
        p, q = P[t], Q[t]
        if not (p == p and q == q and p > 0 and q > 0):
            continue
        if t > a0 and nl > 0:
            pp, qp = P[t - 1], Q[t - 1]
            for i in range(nl):
                dm = 0.0
                if pp == pp and qp == qp:
                    dm = st[i] * (p - pp) + sq[i] * (q - qp)
                dm += -st[i] * p * fl if st[i] > 0 else -st[i] * p * fs
                dm += -sq[i] * q * fl if sq[i] > 0 else -sq[i] * q * fs
                tp[i] += dm; pnl[t] += dm
        if d0 == 0.0:
            d0 = step * q
            gp = q
            continue
        d = d0
        if volc > 0 and ATR[t] == ATR[t] and ATR[t] > 0:
            d = volc * ATR[t]
        last = t == a1
        # exits
        cntb = 0; cnts = 0
        for i in range(nl):
            if dr[i] > 0:
                cntb += 1
            else:
                cnts += 1
        i = 0
        while i < nl:
            gr = st[i] * (p - pe[i]) + sq[i] * (q - qe[i])
            c_side = cntb if dr[i] > 0 else cnts
            eff = tg[i]
            if alpha > 0 and K > 1:
                eff = tg[i] * max(0.25, 1.0 - alpha * (c_side - 1) / (K - 1))
            why = 0
            if gr >= eff:
                why = 1
            elif lmult > 0 and gr <= -lmult * tg[i]:
                why = 2
            elif tstop > 0 and t - et[i] >= tstop:
                why = 3
            elif nstop > 0 and dr[i] * (qe[i] - q) >= nstop * dd_[i]:
                why = 5
            elif last:
                why = 4
            if why:
                x = -tk * (abs(st[i]) * p + abs(sq[i]) * q)
                tp[i] += x; pnl[t] += x
                if nt < T.shape[0]:
                    T[nt, 0] = et[i]; T[nt, 1] = t; T[nt, 2] = dr[i]; T[nt, 3] = tp[i]; T[nt, 4] = why; T[nt, 5] = st[i]; nt += 1
                if dr[i] > 0:
                    cntb -= 1
                else:
                    cnts -= 1
                nl -= 1
                st[i] = st[nl]; sq[i] = sq[nl]; pe[i] = pe[nl]; qe[i] = qe[nl]; tp[i] = tp[nl]
                et[i] = et[nl]; dr[i] = dr[nl]; dd_[i] = dd_[nl]; tg[i] = tg[nl]
                continue
            i += 1
        if last:
            break
        ok = allow[t] if usebond else True
        if ok:
            kb = math.ceil(gp / d) - 1
            ka = math.floor(gp / d) + 1
            for s in range(2):
                dirn = 1 if s == 0 else -1
                if trm > 0 and TR[t] == TR[t] and dirn * TR[t] < -trm * step:
                    continue                        # strong trend against this side: no new entries
                for j in range(nent):
                    k = kb - j if dirn > 0 else ka + j
                    L = k * d
                    if (dirn > 0 and q > L) or (dirn < 0 and q < L):
                        break
                    cnt = 0; io = -1; eo = 1 << 62
                    for ii in range(nl):
                        if dr[ii] == dirn:
                            cnt += 1
                            if et[ii] < eo:
                                eo = et[ii]; io = ii
                    if cnt >= K:
                        if not oldest or io < 0:
                            break
                        x = -tk * (abs(st[io]) * p + abs(sq[io]) * q)
                        tp[io] += x; pnl[t] += x
                        if nt < T.shape[0]:
                            T[nt, 0] = et[io]; T[nt, 1] = t; T[nt, 2] = dr[io]; T[nt, 3] = tp[io]; T[nt, 4] = 6; T[nt, 5] = st[io]; nt += 1
                        nl -= 1
                        st[io] = st[nl]; sq[io] = sq[nl]; pe[io] = pe[nl]; qe[io] = qe[nl]; tp[io] = tp[nl]
                        et[io] = et[nl]; dr[io] = dr[nl]; dd_[io] = dd_[nl]; tg[io] = tg[nl]
                    h = 1.0
                    if hmode == 1:
                        h = BD[t] if BD[t] == BD[t] else 1.0
                        h = min(5.0, max(0.2, h)) * ns
                    else:
                        h = 1.0
                    st[nl] = dirn * ns; sq[nl] = -dirn * h
                    pe[nl] = p; qe[nl] = q; et[nl] = t; dr[nl] = dirn; dd_[nl] = d
                    tg[nl] = (tmult * d * ns) if tmult > 0 else target * ns
                    c = tk * (ns * p + h * q)
                    tp[nl] = -c; pnl[t] -= c
                    nl += 1
        gp = q
        nopen[t] = nl
        u = 0.0
        for i in range(nl):
            u += tp[i]
        unrl[t] = u
    return pnl, T[:nt].copy(), nopen, unrl


def make(name, **kw):
    v = dict(USER, step=GRID[name]["ustep"][-1], target=GRID[name]["utarget"][1]); v.update(kw)
    return np.array([float(v[k]) for k in F])


def space(name, rng):
    G = GRID[name]
    user = [make(name, step=s, target=t) for s in G["ustep"] for t in G["utarget"]]
    opts = dict(step=G["step"], target=G["target"], volc=(0.0,) + G["volc"], tmult=(0.0, 0.5, 1.0, 2.0),
                alpha=(0.0, 0.5, 0.8), K=(2, 4, 8), nent=(1, 3), ns=(1, 2), hmode=(0, 1), oldest=(0, 1),
                tstop=(0,) + G["tstop"], lmult=(0.0, 2.0, 4.0, 8.0), nstop=(0, 3, 6), trm=(0.0, 1.0, 2.0), bond=(0, 1))
    one = []                                    # one lever at a time on the user's middle step / target
    for k, vals in opts.items():
        if k in ("step", "target"):
            continue
        for v in vals:
            if v != USER.get(k):
                one.append(make(name, step=G["ustep"][-1], target=G["utarget"][1], **{k: v}))
    rnd = []
    for _ in range(N_RANDOM):
        v = {k: vals[rng.integers(len(vals))] for k, vals in opts.items()}
        if rng.random() < 0.5:                  # half of the random draws keep most user rules (sparser changes)
            for k in rng.choice([k for k in USER], size=8, replace=False):
                v[k] = USER[k]
        rnd.append(make(name, **v))
    allc = user + one + rnd
    uniq, seen = [], set()
    for c in allc:
        key = tuple(np.round(c, 8))
        if key not in seen:
            seen.add(key); uniq.append(c)
    return np.array(uniq), len(user)


def space_structured(name, rng=None):
    """Smaller, structured space (fewer trials, less overfitting): the user's 3x3 step x $target grid, times
    on/off for the five additions that helped most often in the random search's leave-one-out:
    bond filter, trend filter (1 x step), time stop (middle value), loss stop (4 x target), target = 1 x spacing."""
    G = GRID[name]
    user = [make(name, step=s, target=t) for s in G["ustep"] for t in G["utarget"]]
    out = list(user)
    import itertools as it
    for bits in it.product((0, 1), repeat=5):
        if not any(bits):
            continue
        b, tr_, ts, ls, tm = bits
        for s in G["ustep"]:
            for t in (G["utarget"] if not tm else G["utarget"][:1]):
                out.append(make(name, step=s, target=t, bond=b, trm=1.0 if tr_ else 0.0, tstop=G["tstop"][1] if ts else 0,
                                lmult=4.0 if ls else 0.0, tmult=1.0 if tm else 0.0))
    return np.array(out), len(user)


def feats(D):
    q = pd.Series(D.Q)
    atr = q.diff().abs().rolling(20, min_periods=10).mean().to_numpy(float)
    tr = (q.ewm(span=20).mean() / q.ewm(span=100).mean() - 1).to_numpy(float)
    return atr, tr


def run(D, px, prm, a0, a1, X):
    ATR, TR, BD, allow = X
    return follow_x(px, D.Q, ATR, TR, BD, allow, a0, a1, prm, TK, COSTS.funding_long_annual / D.bpy,
                    COSTS.funding_short_annual / D.bpy)


def is_score(pnl, T, ai, floor):
    x = pnl[:ai]
    if len(T) == 0 or int((T[:, 1] < ai).sum()) < 10:
        return np.nan
    eq = np.cumsum(x); dd = (eq - np.maximum.accumulate(eq)).min()
    return eq[-1] / max(-dd, floor)


def oos_run(D, px, picks, X):
    pnl = np.zeros(D.n); un = np.zeros(D.n); no = np.zeros(D.n); Ts = []
    for (ai, bi), prm in picks:
        if prm is None:
            continue
        p, T, nop, u = run(D, px, prm, ai, bi, X)
        pnl += p; un += u; no = np.maximum(no, nop)
        if len(T):
            Ts.append(T)
    return pnl, (np.vstack(Ts) if Ts else np.zeros((0, 6))), no, un


def stats(D, pnl, T, no, un):
    m = D.idx >= D.oos_start
    eq = np.cumsum(pnl[m]); dd = float((eq - np.maximum.accumulate(eq)).min()) if m.any() else 0.0
    tp = T[:, 3] if len(T) else np.zeros(0); rs = T[:, 4] if len(T) else np.zeros(0)
    w, l = tp[tp > 0], tp[tp < 0]
    d = daily_series(D, pnl).to_numpy()
    tot = float(pnl[m].sum())
    return {"_d": d, "total": tot, "max_dd_mtm": dd, "ret_dd": tot / -dd if dd < 0 else float("nan"),
            "trades": int(len(tp)), "win_rate": float((tp > 0).mean()) if len(tp) else float("nan"),
            "profit_factor": float(w.sum() / -l.sum()) if l.sum() < 0 else float("nan"),
            "realized": float(tp[rs != 4].sum()), "open_stuck": float(tp[rs == 4].sum()),
            "worst_open": float(un[m].min()) if m.any() else 0.0, "max_open": int(no[m].max()) if m.any() else 0,
            "exits": {str(int(k)): int(v) for k, v in zip(*np.unique(rs, return_counts=True))},
            "sharpe": float(d.mean() / d.std() * math.sqrt(D.ann)) if len(d) > 2 and d.std() > 0 else float("nan")}


def desc(prm):
    v = {k: prm[IX[k]] for k in F}
    out = [f"step {v['step']*100:g}%"]
    out.append(f"spacing {v['volc']:g}xATR" if v["volc"] > 0 else "")
    out.append(f"target {v['tmult']:g}x spacing" if v["tmult"] > 0 else f"target ${v['target']:g}")
    for k, lab in (("alpha", "tighten"), ("lmult", "loss stop x tgt"), ("nstop", "step stop"), ("trm", "trend filter x step"),
                   ("tstop", "time stop bars")):
        if v[k] > 0:
            out.append(f"{lab} {v[k]:g}")
    if v["K"] != 8: out.append(f"cap {int(v['K'])}")
    if v["nent"] != 3: out.append(f"entries {int(v['nent'])}")
    if v["oldest"]: out.append("close oldest")
    if v["bond"]: out.append("bond filter")
    if v["ns"] != 1: out.append(f"{int(v['ns'])} ticker shares")
    if v["hmode"]: out.append("QQQ hedge = beta$")
    return ", ".join(x for x in out if x)


def main(names, kind="random"):
    rng = np.random.default_rng(SEED)
    res, rows = {}, []
    tickers = [t for t in TICKERS]
    for name in names:
        t0 = time.time()
        D = Panel(name)
        C, n_user = (space if kind == "random" else space_structured)(name, rng)
        atr, tr = feats(D)
        allow = bond_filter(D)
        folds = []
        for a, b in D.folds:
            ai, bi = int(np.searchsorted(D.idx, a)), min(int(np.searchsorted(D.idx, b)), D.n - 1)
            if ai >= D.n - 1 or ai < 20:
                continue
            folds.append((ai, bi))
        P, X, full = {}, {}, {}
        for tk in tickers:
            if tk not in D.cols:
                continue
            px = D.P[:, D.cols.index(tk)]
            if np.isfinite(px[D.idx >= D.oos_start]).sum() < 50:
                continue
            bd, _ = dollar_beta(D, px, D.beta_win[0])
            P[tk], X[tk] = px, (atr, tr, bd, allow)
            a0 = int(np.flatnonzero(np.isfinite(px))[0])
            full[tk] = [run(D, px, c, a0, D.n - 1, X[tk]) for c in C]
        print(f"[{name}] {len(C)} configs x {len(P)} pairs simulated ({time.time()-t0:.0f}s)", file=sys.stderr)
        port_srs = np.full(len(C), np.nan)
        for ci in range(len(C)):
            dp = daily_series(D, sum(full[tk][ci][0] for tk in P)).to_numpy()
            if dp.std() > 0:
                port_srs[ci] = dp.mean() / dp.std()
        floor = float(np.median(C[:, IX["target"]]))
        # in-sample scores [config, fold] per pair and pooled
        S = {tk: np.array([[is_score(f[0], f[1], ai, floor) for ai, _ in folds] for f in full[tk]]) for tk in P}
        pooled = np.full((len(C), len(folds)), np.nan)
        for ci in range(len(C)):
            for fi, (ai, _) in enumerate(folds):
                pn = sum(full[tk][ci][0][:ai] for tk in P)
                ntr = sum(int((full[tk][ci][1][:, 1] < ai).sum()) for tk in P if len(full[tk][ci][1]))
                if ntr < 10 * len(P) // 2:
                    continue
                eq = np.cumsum(pn); dd = (eq - np.maximum.accumulate(eq)).min()
                pooled[ci, fi] = eq[-1] / max(-dd, floor * len(P))
        modes = {}
        # user design: step x target among the 3x3 user grid, per pair (as in the earlier study, Calmar-ranked here)
        def pick(score, idx):
            out = []
            for fi, f in enumerate(folds):
                s = score[idx, fi]
                out.append((f, C[idx[int(np.nanargmax(s))]] if np.isfinite(s).any() else None))
            return out
        uidx, aidx = np.arange(n_user), np.arange(len(C))
        modes["user design"] = {tk: pick(S[tk], uidx) for tk in P}
        modes["optimized per pair"] = {tk: pick(S[tk], aidx) for tk in P}
        pp = pick(pooled, aidx)
        modes["optimized pooled"] = {tk: pp for tk in P}
        out_modes = {}
        for mode, picks in modes.items():
            series = {}
            for tk in P:
                pnl, T, no, un = oos_run(D, P[tk], picks[tk], X[tk])
                s = stats(D, pnl, T, no, un)
                s["picks"] = [desc(p) if p is not None else None for _, p in picks[tk]]
                s["last_pick"] = s["picks"][-1]
                s["_pnl"] = pnl
                series[tk] = s
            # DSR: deflate by the number of configs tried and the dispersion of their full-sample Sharpes
            n_tr = n_user if mode == "user design" else len(C)
            for tk, s in series.items():
                srs = []
                for ci in (uidx if mode == "user design" else aidx):
                    dd_ = daily_series(D, full[tk][ci][0]).to_numpy()
                    if len(dd_) > 2 and dd_.std() > 0:
                        srs.append(dd_.mean() / dd_.std())
                s["dsr"] = psr(s.pop("_d"), dsr_sr0(srs, max(2, n_tr)))
            tot = sum(s["_pnl"] for s in series.values())
            m = D.idx >= D.oos_start
            eq = np.cumsum(tot[m]); dd = float((eq - np.maximum.accumulate(eq)).min())
            dp = daily_series(D, tot).to_numpy()
            sub = port_srs[:n_user] if mode == "user design" else port_srs
            out_modes[mode] = {"series": series, "n_configs": int(n_tr),
                               "portfolio": {"total": float(tot[m].sum()), "max_dd_mtm": dd, "ret_dd": float(tot[m].sum() / -dd) if dd < 0 else None,
                                             "sharpe": float(dp.mean() / dp.std() * math.sqrt(D.ann)) if dp.std() > 0 else None,
                                             "dsr": psr(dp, dsr_sr0(list(sub[np.isfinite(sub)]), max(2, n_tr))),
                                             "open_stuck": float(sum(s["open_stuck"] for s in series.values())),
                                             "trades": int(sum(s["trades"] for s in series.values()))}}
        # leave-one-out on the pooled and per-pair picks: reset one lever to the user's value
        loo = {}
        for mode in ("optimized pooled", "optimized per pair"):
            base = out_modes[mode]["portfolio"]
            for lever, keys in LEVERS.items():
                tot = np.zeros(D.n)
                for tk in P:
                    pk = []
                    for f, prm in modes[mode][tk]:
                        if prm is None:
                            pk.append((f, None)); continue
                        q_ = prm.copy()
                        for k in keys:
                            q_[IX[k]] = USER[k]
                        pk.append((f, q_))
                    tot += oos_run(D, P[tk], pk, X[tk])[0]
                m = D.idx >= D.oos_start
                eq = np.cumsum(tot[m]); dd = float((eq - np.maximum.accumulate(eq)).min())
                loo.setdefault(mode, {})[lever] = {"total_without": float(tot[m].sum()), "dd_without": dd,
                                                    "d_total": base["total"] - float(tot[m].sum()), "d_dd": base["max_dd_mtm"] - dd,
                                                    "used_in_folds": int(sum(any(p is not None and p[IX[k]] != USER[k] for k in keys)
                                                                             for _, p in modes[mode][next(iter(P))]))}
        for mode, v in out_modes.items():
            for tk, s in v["series"].items():
                s.pop("_pnl", None)
                rows.append({"dataset": name, "mode": mode, "pair": tk, **{k: x for k, x in s.items() if k not in ("picks", "exits")},
                             "exits": json.dumps(s["exits"])})
        cnt = Counter(p for p in out_modes["optimized pooled"]["series"][next(iter(P))]["picks"])
        res[name] = {"info": {"bars": D.n, "oos_start": str(D.oos_start)[:10], "end": str(D.idx[-1])[:10], "folds": len(folds),
                              "configs": len(C)},
                     "modes": {m: {"portfolio": v["portfolio"], "n_configs": v["n_configs"]} for m, v in out_modes.items()},
                     "pooled_picks": out_modes["optimized pooled"]["series"][next(iter(P))]["picks"],
                     "pooled_most_picked": cnt.most_common(3), "leave_one_out": loo,
                     "per_pair_picks": {tk: s["picks"] for tk, s in out_modes["optimized per pair"]["series"].items()}}
        print(f"[{name}] done ({time.time()-t0:.0f}s): " + ", ".join(f"{m} {v['portfolio']['total']:.0f}/{v['portfolio']['max_dd_mtm']:.0f}"
                                                         for m, v in out_modes.items()), file=sys.stderr)
    json.dump(res, open(ROOT / f"results/revert_optimize_{kind}.json", "w"), indent=1, default=str)
    pd.DataFrame(rows).to_csv(ROOT / f"results/revert_optimize_{kind}_pairs.csv", index=False)


if __name__ == "__main__":
    a = sys.argv[1:]
    kind = "structured" if "--structured" in a else "random"
    main([x for x in a if not x.startswith("--")] or ["60m", "daily", "1000T_long"], kind)


def portfolio_dsr(name, kind="structured"):
    """Portfolio (sum of pairs) OOS Sharpe and DSR for each mode, deflated by the number of configs and the
    dispersion of the configs' full-sample portfolio Sharpes."""
    rng = np.random.default_rng(SEED)
    D = Panel(name)
    C, n_user = (space if kind == "random" else space_structured)(name, rng)
    atr, tr = feats(D); allow = bond_filter(D)
    P = {}
    for tk in TICKERS:
        if tk in D.cols:
            px = D.P[:, D.cols.index(tk)]
            if np.isfinite(px[D.idx >= D.oos_start]).sum() >= 50:
                P[tk] = (px, (atr, tr, dollar_beta(D, px, D.beta_win[0])[0], allow))
    tot = np.zeros((len(C), D.n))
    for tk, (px, X) in P.items():
        a0 = int(np.flatnonzero(np.isfinite(px))[0])
        for ci, c in enumerate(C):
            tot[ci] += run(D, px, c, a0, D.n - 1, X)[0]
    srs = []
    for ci in range(len(C)):
        d = daily_series(D, tot[ci]).to_numpy()
        srs.append(d.mean() / d.std() if d.std() > 0 else np.nan)
    srs = np.array(srs)
    return D, srs, n_user


def report(kind="structured"):
    r = json.load(open(ROOT / f"results/revert_optimize_{kind}.json"))
    df = pd.read_csv(ROOT / f"results/revert_optimize_{kind}_pairs.csv")
    rr = json.load(open(ROOT / "results/revert_optimize_random.json")) if kind == "structured" else None
    md = lambda x: "```\n" + x.to_string(index=False) + "\n```"
    L = ["# Revert grid optimization: return / MTM drawdown, nested walk-forward (paper research)\n",
         "Pairs: the 10 live paper pairs (QQQ vs MU, AMD, SNDK, CRWV, DELL, LITE, NVDA, AVGO, WDC, STX). Bonds never traded.",
         "Selection inside each outer fold uses only earlier data (in-sample return / |MTM max DD|, >= 10 closed trades); "
         "the picked config trades the next fold from flat; open positions at the fold end are marked (stuck P&L).",
         f"Structured space: {r['60m']['info']['configs']} configs (user 3x3 step x $target grid x on/off of 5 additions). "
         f"Random space (for lever discovery): {rr['60m']['info']['configs'] if rr else '-'} configs over all levers.\n"]
    L.append("## Portfolio totals (sum of 10 pairs, OOS)\n")
    rows = []
    for src, R in (("structured", r), ("random", rr)):
        if R is None:
            continue
        for ds, v in R.items():
            for m, x in v["modes"].items():
                if src == "random" and m == "user design":
                    continue
                p = x["portfolio"]
                rows.append(dict(dataset=ds, search=src if m != "user design" else "-", mode=m, total=p["total"], max_dd_mtm=p["max_dd_mtm"],
                                 ret_dd=p["ret_dd"], sharpe=p.get("sharpe"), dsr=p.get("dsr"), open_stuck=p.get("open_stuck"),
                                 trades=p.get("trades"), configs=x["n_configs"]))
    L.append(md(pd.DataFrame(rows).round(3)))
    for ds in r:
        x = df[df.dataset == ds]
        L.append(f"\n## {ds}: per pair, user design vs optimized pooled (structured)\n")
        a = x[x["mode"] == "user design"].set_index("pair"); b = x[x["mode"] == "optimized pooled"].set_index("pair")
        t = pd.DataFrame({"user_total": a.total, "user_mtm_dd": a.max_dd_mtm, "user_ret_dd": a.ret_dd, "user_win": a.win_rate,
                          "user_pf": a.profit_factor, "user_dsr": a.dsr, "opt_total": b.total, "opt_mtm_dd": b.max_dd_mtm,
                          "opt_ret_dd": b.ret_dd, "opt_win": b.win_rate, "opt_pf": b.profit_factor, "opt_dsr": b.dsr,
                          "user_stuck": a.open_stuck, "opt_stuck": b.open_stuck}).reset_index()
        L.append(md(t.round(2)))
        L.append(f"\nPooled picks per fold ({ds}):\n")
        L += [f"- fold {i + 1}: {p}" for i, p in enumerate(r[ds]["pooled_picks"])]
        L.append(f"\nLeave-one-out ({ds}, pooled): P&L and drawdown change when the lever is reset to the user's rule "
                 "(positive d_total = the lever added P&L; positive d_dd = the lever made the drawdown smaller)\n")
        lo = []
        for src, R in (("structured", r), ("random", rr)):
            if R is None:
                continue
            for lever, v in R[ds]["leave_one_out"]["optimized pooled"].items():
                if v["used_in_folds"]:
                    lo.append(dict(search=src, lever=lever, folds_used=v["used_in_folds"], d_total=v["d_total"], d_dd=v["d_dd"]))
        L.append(md(pd.DataFrame(lo).round(0)))
    L.append(DIFF)
    (ROOT / "docs/revert_optimize_report.md").write_text("\n".join(L) + "\n")


DIFF = """
## User design vs optimized (60m, the live timeframe): rule by rule

| Rule | User design | Optimized (latest walk-forward pick) | Why / OOS impact (leave-one-out, pooled) |
|---|---|---|---|
| Sizing | 1 ticker share : 1 QQQ share | unchanged | 2 ticker shares or a beta$ QQQ hedge raised MTM drawdown (random search: -$535 P&L, drawdown $4.9k larger) |
| Anchor | follows the price, 3 entries/side | unchanged | ATR spacing added +$1.9k but drawdown $4.2k larger; entries 1 vs 3 ~0 |
| Step | 2% of QQQ | 0.5% (re-picked each fold: 2% early, 0.5% the last 3 folds) | picked in-sample per fold |
| Target | fixed $ per pair ($4-16) | fixed $8 (spacing-multiple target only helped daily: +$1.9k) | picked in-sample per fold |
| Exit for stuck inventory | none (hold) | time stop 140 bars (~20 trading days) in the last 4 folds | 60m: -$0.2k (mixed); daily: +$3.6k and drawdown $3.7k smaller |
| Loss stop / step stop / close-oldest / tighten when loaded | none | not used | no consistent help |
| Trend filter | none | no new entries against QQQ's trend (EMA20/EMA100 gap > 1 step) | +$5.0k, drawdown $0.8k smaller (all 10 folds) |
| Bond filter (TLT never traded) | none | new entries only while 70-bar QQQ-TLT corr < 0 | +$7.9k, drawdown $8.5k smaller (all 10 folds) |
| Cap per side | 8 | 8 | cap 2-4 mixed |

Caveats: (1) the five on/off additions of the structured space were chosen after seeing the random search's
leave-one-out results, so the structured result is optimistic; (2) portfolio DSR is ~0 after deflating by the
192 (531) configs tried: the improvement is mostly lower exposure and smaller stuck inventory, not a proven edge;
(3) daily and 1000-trade bars stay negative after optimization (smaller losses); (4) the live engine runs on
100-trade bars, so the filters would have to be computed on 60m bars inside the engine before going live on paper.
"""
