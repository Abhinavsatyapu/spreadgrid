"""Stat-arb v2 study (PAPER ONLY): starting rules vs optimized rules, strict walk-forward + nested WF + DSR.

Data: 60m exchange closes 2024-01 .. 2026-11 (data/intraday/close_60m.csv.gz) standing in for Hyperliquid
perps. Pairs: QQQ vs 17 high-beta tickers (v1) + same-sector stock pairs (both legs traded).

Stage 1  every (pair, sizing, variant) is simulated once over all data (causal signals); trades kept.
Stage 2  a FAMILY = (universe, sizing, pair filter, choice). For each quarterly OOS fold, using only data
         before the fold: select pairs (filter on the trailing 900 bars), choose variant(s) by in-sample
         trade t-stat (pooled = one variant for all selected pairs; per_pair = each pair its own), then run
         the joint portfolio simulator with risk limits over the fold. Trades belong to the fold that opened
         them and run to their natural exit.
Stage 3  NESTED: at each outer fold, the family with the best OOS Sharpe on P&L realised BEFORE that fold
         is traded (first two folds: starting rules). This is the honest 'optimized' result.
Statistics: daily MTM Sharpe, block-bootstrap CI, PSR, Deflated Sharpe (Bailey & Lopez de Prado 2014)
against the dispersion of all family Sharpes, n_trials = families (lenient) or families x variants (strict).
Edge bar: DSR >= 0.95 with >= 30 trades and >= 20 OOS days.

    python research/statarb_v2.py   -> results/statarb_v2*.json/csv, docs/statarb_report_v2.md, config/statarb_rules.json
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))
from edge_search import boot_ci, dsr_sr0, psr  # noqa: E402
from spreadgrid import statarb2 as S  # noqa: E402

QQQ_PAIRS = ["MU", "AMD", "SNDK", "DELL", "LITE", "NVDA", "AVGO", "WDC", "CRWV", "STX", "AAOI", "IREN", "BE",
             "MRVL", "ARM", "INTC", "RKLB"]
SECTOR_PAIRS = [  # (A, B, sector): economic link first, statistics second (Vidyamurthy; Quantopian lecture warning)
    ("MU", "SNDK", "memory"), ("MU", "WDC", "memory"), ("SNDK", "WDC", "memory"), ("WDC", "STX", "memory"),
    ("MU", "STX", "memory"), ("NVDA", "AMD", "semis"), ("AVGO", "NVDA", "semis"), ("AMD", "AVGO", "semis"),
    ("MRVL", "AVGO", "semis"), ("AMD", "INTC", "semis"), ("ARM", "NVDA", "semis"), ("LRCX", "AMAT", "semicap"),
    ("TSM", "NVDA", "semis"), ("QCOM", "AVGO", "semis"), ("MRVL", "AMD", "semis"), ("TSM", "AVGO", "semis"),
    ("LITE", "AAOI", "optical"), ("LITE", "COHR", "optical"), ("COHR", "AAOI", "optical"), ("CIEN", "LITE", "optical"),
    ("IREN", "NBIS", "neocloud"), ("CRWV", "NBIS", "neocloud"), ("IREN", "CIFR", "miners/AI hosting"),
    ("MSTR", "COIN", "crypto"), ("COIN", "HOOD", "brokers/crypto"), ("DELL", "SMCI", "servers"),
]
LS = (35, 70, 140)
Z_IN, Z_OUT, Z_STOP = (1.5, 2.0, 2.5), (0.0, 0.5), (3.0, 4.0)
FILTERS = ("none", "bond", "calm")
TS_K = (2.0, 3.0)
ENTRY = ("level", "cross")
VARIANTS = [dict(beta=b, L=L, z_in=zi, z_out=zo, z_stop=zs, filt=f, tk=k, entry=e)
            for b, L, zi, zo, zs, f, k, e in itertools.product(S.BETAS, LS, Z_IN, Z_OUT, Z_STOP, FILTERS, TS_K, ENTRY)]
START_RULE = dict(beta="ret_kalman", L=70, z_in=2.0, z_out=0.5, z_stop=4.0, filt="bond", tk=3.0, entry="level")
START_VI = VARIANTS.index(START_RULE)
SIZINGS = ("shares", "beta", "beta_vt")      # shares = 1:1 for QQQ pairs, equal dollars for stock pairs
PAIR_FILTERS = ("none", "coint", "loose")
CHOICE = ("pooled", "per_pair")
UNIVERSES = ("qqq", "qqq+sector", "sector")
GROSS = 1000.0
RISK = dict(max_open=8, usd_stop=40.0)       # fixed risk layer (not optimized): 8 open pairs, $40 stop per pair
COST = dict(taker_bps=4.5, slip_bps=3.0, fund_long=0.065, fund_short=0.03)
SEL_WIN = 900
MIN_IS_TRADES = 8
ANN = 252


# --------------------------------------------------------------------------- data
class Data:
    def __init__(self):
        px = pd.read_csv(ROOT / "data/intraday/close_60m.csv.gz", index_col=0, parse_dates=True)
        px = px[px["QQQ"].notna()]
        self.px, self.idx, self.n = px, px.index, len(px)
        self.ty = (self.idx - self.idx[0]).total_seconds().to_numpy() / (365.25 * 86400)
        self.day = pd.factorize(self.idx.tz_convert("America/New_York").normalize())[0]
        q, tlt = np.log(px.QQQ.astype(float)), np.log(px.TLT.astype(float).ffill())
        bc = q.diff().rolling(140, min_periods=70).corr(tlt.diff()).to_numpy()
        self.allow_bond = np.nan_to_num(bc, nan=0.0) < 0
        rv = q.diff().rolling(35, min_periods=20).std()
        thr = rv.rolling(1764, min_periods=300).quantile(0.8).shift(1)
        self.allow_calm = (rv <= thr).fillna(True).to_numpy()   # skip the top-20% QQQ volatility regime
        self.bond_corr_now = float(bc[np.isfinite(bc)][-1])
        tz = self.idx.tz
        self.folds, a = [], pd.Timestamp("2024-07-01", tz=tz)
        while a < self.idx[-1]:
            b = a + pd.DateOffset(months=3)
            self.folds.append((int(self.idx.searchsorted(a)), int(self.idx.searchsorted(b))))
            a = b
        self.oos0 = self.folds[0][0]
        pairs = [(t, "QQQ", "qqq") for t in QQQ_PAIRS] + [(a, b, s) for a, b, s in SECTOR_PAIRS]
        self.pairs = [p for p in pairs if p[0] in px and p[1] in px and px[p[0]].notna().sum() > 1500
                      and px[p[1]].notna().sum() > 1500]

    def leg(self, t):
        return self.px[t].astype(float).ffill().to_numpy()

    def daily(self, pnl, a=0, b=None):
        b = self.n if b is None else b
        d = np.bincount(self.day[a:b] - self.day[a], weights=pnl[a:b], minlength=self.day[b - 1] - self.day[a] + 1)
        return d


D: Data | None = None


def pid(p):
    return f"{p[0]}/{p[1]}"


# --------------------------------------------------------------------------- per pair precompute
_PI: dict = {}
_PS: dict = {}


def pair_inputs(p, sizing):
    k = (pid(p), sizing)
    if k not in _PI:
        _PI[k] = _pair_inputs(p, sizing)
    return _PI[k]


def _pi_job(args):
    return (pid(args[0]), args[1]), _pair_inputs(*args)


def _pair_inputs(p, sizing):
    A, B = D.leg(p[0]), D.leg(p[1])
    valid = np.isfinite(A) & np.isfinite(B) & np.isfinite(D.px[p[0]].to_numpy(float))
    x, y = np.log(A), np.log(B)
    sig, hl = {}, {}
    for bm in S.BETAS:
        b = S.BETA_FN[bm](x, y, S.BETA_W[bm])
        hl[bm] = S.rolling_half_life(x, y, b)
        for L in LS:
            sig[(bm, L)] = (b, S.zscore(x, y, b, L))
    allow = {"none": valid, "bond": valid & D.allow_bond, "calm": valid & D.allow_calm}
    mode = "dollar" if (sizing == "shares" and p[1] != "QQQ") else ("shares" if sizing == "shares" else "beta")
    vs = None
    if sizing == "beta_vt":
        bk = sig[("ret_kalman", 70)][0]
        sr = pd.Series(np.diff(x, prepend=np.nan) - bk * np.diff(y, prepend=np.nan)).rolling(140, min_periods=70).std()
        vs = np.clip(0.012 / sr.to_numpy(), 0.5, 2.0)        # 1.2%/h spread vol target (pre-OOS median ~1.2%)
    return A, B, sig, hl, allow, mode, vs


def size_arrays(A, B, beta, mode, vs):
    return S.shares_for(mode, A, B, beta, GROSS, vs)


def _job(args):
    p, sizing = args
    A, B, sig, hl, allow, mode, vs = pair_inputs(p, sizing)
    out = []
    q_cache = {}
    for vi, v in enumerate(VARIANTS):
        b, z = sig[(v["beta"], v["L"])]
        key = v["beta"]
        if key not in q_cache:
            q_cache[key] = size_arrays(A, B, b, mode, vs)
        qa, qb = q_cache[key]
        tm = S.tmax_from_hl(hl[v["beta"]], v["tk"], v["L"])
        _, _, _, T = S.simulate(A, B, z, allow[v["filt"]], tm, qa, qb, D.ty, start=1, z_in=v["z_in"],
                                z_out=v["z_out"], z_stop=v["z_stop"], entry=v["entry"], usd_stop=RISK["usd_stop"], **COST)
        out.append((T.entry.to_numpy(np.int32), T.exit.to_numpy(np.int32), T.pnl.to_numpy(np.float32)))
    return pid(p), sizing, out


def pair_stats(p, a):
    k = (pid(p), a)
    if k not in _PS:
        _PS[k] = _pair_stats(p, a)
    return _PS[k]


def _pair_stats(p, a):
    """Selection statistics on the trailing SEL_WIN bars before a (EG p, half-life, Hurst, corr, Johansen)."""
    A, B = D.leg(p[0]), D.leg(p[1])
    lo = max(0, a - SEL_WIN)
    x, y = np.log(A[lo:a]), np.log(B[lo:a])
    m = np.isfinite(x) & np.isfinite(y)
    if m.sum() < SEL_WIN // 2:
        return None
    x, y = x[m], y[m]
    eg = S.engle_granger(x, y)
    hl = S.half_life(eg["resid"])
    hu = S.hurst(eg["resid"], 100)
    corr = float(np.corrcoef(np.diff(x), np.diff(y))[0, 1])
    return dict(p=float(eg["p"]), hl=float(hl), hurst=float(hu), corr=corr, beta_eg=float(eg["beta"]),
                jtrace=S.johansen_trace(x, y))


def passes(st, filt):
    if st is None:
        return False
    if filt == "none":
        return True
    if filt == "coint":
        return st["p"] <= 0.10 and 3 <= st["hl"] <= 140 and st["hurst"] < 0.5
    return st["p"] <= 0.25 and st["hurst"] < 0.5 and st["corr"] >= 0.5 and 2 <= st["hl"] <= 280


def tstat(pnl):
    if len(pnl) < MIN_IS_TRADES or pnl.std() == 0:
        return -np.inf
    return float(pnl.mean() / pnl.std() * math.sqrt(len(pnl)))


# --------------------------------------------------------------------------- portfolio runner
def run_portfolio(choices, a, b, sizing):
    """choices: list of (pair, variant dict). Joint sim with the risk layer; entries only in [a, b)."""
    if not choices:
        return np.zeros(D.n), pd.DataFrame(columns=S.TCOLS + ["pair"])
    cols = {k: [] for k in ("A", "B", "Z", "allow", "tm", "qa", "qb")}
    zin, zout, zst, ent = [], [], [], []
    for p, v in choices:
        A, B, sig, hl, allow, mode, vs = pair_inputs(p, sizing)
        bb, z = sig[(v["beta"], v["L"])]
        qa, qb = size_arrays(A, B, bb, mode, vs)
        al = allow[v["filt"]].copy()
        al[:a] = False
        al[b:] = False
        for k, arr in zip(cols, (A, B, z, al, S.tmax_from_hl(hl[v["beta"]], v["tk"], v["L"]), qa, qb)):
            cols[k].append(arr)
        zin.append(v["z_in"]); zout.append(v["z_out"]); zst.append(v["z_stop"]); ent.append(v["entry"])
    st = lambda k: np.column_stack(cols[k])  # noqa: E731
    pnl, pa, en, T = S.simulate(st("A"), st("B"), st("Z"), st("allow"), st("tm"), st("qa"), st("qb"), D.ty,
                                start=max(1, a - 1), z_in=zin, z_out=zout, z_stop=zst, entry=ent,
                                max_open=RISK["max_open"], usd_stop=RISK["usd_stop"], **COST)
    T["pair"] = [pid(choices[int(k)][0]) for k in T.k]
    T["sizing"] = sizing
    return pnl.sum(1), T


def universe(u):
    return [p for p in D.pairs if (u == "qqq" and p[1] == "QQQ") or (u == "sector" and p[1] != "QQQ") or u == "qqq+sector"]


def family_wf(fam, TR):
    """Walk-forward OOS of one family. TR[(pid, sizing)] = list over variants of (entry, exit, pnl)."""
    u, sizing, filt, choice = fam
    fold_pnls = []
    trades, log = [], []
    for fi, (a, b) in enumerate(D.folds):
        pairs = [p for p in universe(u) if passes(pair_stats(p, a), filt)]
        choices = []
        if choice == "pooled":
            best, bs = None, -np.inf
            for vi in range(len(VARIANTS)):
                arr = [TR[(pid(p), sizing)][vi] for p in pairs]
                s = tstat(np.concatenate([t[2][t[1] < a] for t in arr])) if arr else -np.inf
                if s > bs:
                    best, bs = vi, s
            if best is not None:
                choices = [(p, VARIANTS[best]) for p in pairs]
            log.append(dict(fold=fi, pairs=len(pairs), variant=best, is_t=round(bs, 2)))
        else:
            for p in pairs:
                arr = TR[(pid(p), sizing)]
                sc = [tstat(t[2][t[1] < a]) for t in arr]
                vi = int(np.argmax(sc))
                if sc[vi] > 2.0:                   # per-pair choice must be significant in-sample (t > 2)
                    choices.append((p, VARIANTS[vi]))
            log.append(dict(fold=fi, pairs=len(choices)))
        fp, T = run_portfolio(choices, a, b, sizing)
        fold_pnls.append(fp)
        T["fold"] = fi
        trades.append(T)
    return fold_pnls, pd.concat(trades, ignore_index=True), log


def single_shot(TR):
    """Pre-registered single shot: choose (universe, sizing, variant) ONCE by in-sample trade t-stat on
    trades closed before the first OOS fold (all pairs of the universe, no pair filter), then trade the
    whole OOS span untouched with the risk layer. Also returns the best variant per (universe, sizing)."""
    a = D.oos0
    table = []
    for u in UNIVERSES:
        for sz in SIZINGS:
            pairs = universe(u)
            best, bs = None, -np.inf
            for vi in range(len(VARIANTS)):
                s = tstat(np.concatenate([TR[(pid(p), sz)][vi][2][TR[(pid(p), sz)][vi][1] < a] for p in pairs]))
                if s > bs:
                    best, bs = vi, s
            table.append(dict(universe=u, sizing=sz, vi=best, is_t=bs))
    pick = max(table, key=lambda r: r["is_t"])
    rows = []
    for r in table:
        pairs = universe(r["universe"])
        pnl, T = run_portfolio([(p, VARIANTS[r["vi"]]) for p in pairs], a, D.n, r["sizing"])
        r.update(pnl=pnl, T=T)
        rows.append(r)
    return pick, rows


def start_rules_wf(TR=None):
    """Starting rules (v1 pooled rule): fixed, QQQ pairs, 1:1 shares, no pair filter, no risk layer."""
    fold_pnls = []
    trades = []
    for fi, (a, b) in enumerate(D.folds):
        pairs = universe("qqq")
        pnl = np.zeros(D.n)
        for p in pairs:
            A, B, sig, hl, allow, mode, vs = pair_inputs(p, "shares")
            v = START_RULE
            bb, z = sig[(v["beta"], v["L"])]
            qa, qb = size_arrays(A, B, bb, mode, vs)
            al = allow[v["filt"]].copy(); al[:a] = False; al[b:] = False
            pp, _, _, T = S.simulate(A, B, z, al, S.tmax_from_hl(hl[v["beta"]], v["tk"], v["L"]), qa, qb, D.ty,
                                     start=max(1, a - 1), z_in=v["z_in"], z_out=v["z_out"], z_stop=v["z_stop"], **COST)
            pnl += pp.sum(1)
            T["pair"] = pid(p); T["fold"] = fi
            trades.append(T)
        fold_pnls.append(pnl)
    return fold_pnls, pd.concat(trades, ignore_index=True)


# --------------------------------------------------------------------------- stats
def stats(pnl, T, n_trials=1, sr_pool=None, a=None, upto=None):
    a = D.oos0 if a is None else a
    d = D.daily(pnl, a, upto)
    d = d[np.isin(np.arange(len(d)), np.unique(D.day[a:upto] - D.day[a]))]
    sr = float(d.mean() / d.std() * math.sqrt(ANN)) if d.std() > 0 else 0.0
    sr0 = dsr_sr0(sr_pool, n_trials) if sr_pool is not None and len(sr_pool) > 1 and n_trials > 1 else 0.0
    n = len(T)
    w = T.pnl[T.pnl > 0] if n else pd.Series(dtype=float)
    l = T.pnl[T.pnl <= 0] if n else pd.Series(dtype=float)
    out = dict(trades=n, net=round(float(pnl[a:upto].sum()), 2), max_dd=round(S.max_drawdown(pnl[a:upto]), 2),
               sharpe=round(sr, 2), sharpe_ci=[round(x, 2) for x in boot_ci(d, ANN, block=5)],
               psr=round(psr(d, 0.0), 3), dsr=round(psr(d, sr0), 3) if n_trials > 1 else None,
               n_trials=n_trials, oos_days=int(len(d)),
               win_pct=round(100 * len(w) / n, 1) if n else None,
               pf=round(float(w.sum() / -l.sum()), 2) if n and l.sum() < 0 else None,
               avg_trade=round(float(T.pnl.mean()), 2) if n else None,
               avg_hold_h=round(float(T.bars.mean()), 1) if n else None,
               exits={S.REASONS[int(k)]: int(c) for k, c in T.reason.value_counts().items()} if n else {})
    out["calmar"] = round(out["net"] / -out["max_dd"], 2) if out["max_dd"] < 0 else None
    out["edge"] = bool(out["dsr"] is not None and out["dsr"] >= 0.95 and n >= 30 and len(d) >= 20)
    return out


def per_pair(T, pnl_by_pair=None):
    rows = []
    for k, g in T.groupby("pair"):
        rows.append(dict(pair=k, trades=len(g), net=round(float(g.pnl.sum()), 2),
                         win_pct=round(100 * float((g.pnl > 0).mean()), 1), avg=round(float(g.pnl.mean()), 2),
                         worst=round(float(g.pnl.min()), 2), hold_h=round(float(g.bars.mean()), 1)))
    return sorted(rows, key=lambda r: -r["net"])


def main():
    global D
    t0 = time.time()
    D = Data()
    print(f"{len(D.pairs)} pairs, {len(VARIANTS)} variants, {len(D.folds)} folds, n={D.n}", flush=True)
    jobs = [(p, s) for p in D.pairs for s in SIZINGS]
    with mp.get_context("fork").Pool(7) as pool:
        for k, v in pool.imap_unordered(_pi_job, jobs):
            _PI[k] = v
        for p in D.pairs:
            pass
    for p in D.pairs:
        for a, _ in D.folds:
            pair_stats(p, a)
        pair_stats(p, D.n)
    print(f"  inputs cached {time.time() - t0:.0f}s", flush=True)
    TR = {}
    with mp.get_context("fork").Pool(7) as pool:
        for i, (k, s, out) in enumerate(pool.imap_unordered(_job, jobs, chunksize=1)):
            TR[(k, s)] = out
            if i % 20 == 0:
                print(f"  stage1 {i}/{len(jobs)} {time.time() - t0:.0f}s", flush=True)
    fams = [f for f in itertools.product(UNIVERSES, SIZINGS, PAIR_FILTERS, CHOICE)]
    print(f"stage2: {len(fams)} families", flush=True)
    _G["TR"] = TR
    with mp.get_context("fork").Pool(7) as pool:
        raw = dict(zip(fams, pool.map(_fam_job, fams, chunksize=1)))
    res = {f: (np.sum(fp, 0), T, log, fp) for f, (fp, T, log) in raw.items()}
    print(f"  stage2 done {time.time() - t0:.0f}s", flush=True)
    sfp, sT = start_rules_wf()
    sp = np.sum(sfp, 0)
    srp, srT = run_portfolio([(p, START_RULE) for p in universe("qqq")], D.oos0, D.n, "shares")
    ss_pick, ss_rows = single_shot(TR)
    # nested: at fold k trade the family whose realised OOS P&L before fold k has the best Sharpe
    nested_pnl, nested_T, picks = np.zeros(D.n), [], []
    for fi, (a, b) in enumerate(D.folds):
        if fi < 2:
            pick = "start"
        else:
            best, bs = None, -np.inf
            for f, (pnl, T, _, _) in res.items():
                d = D.daily(pnl, D.oos0, a)
                s = d.mean() / d.std() if d.std() > 0 else -np.inf
                if s > bs:
                    best, bs = f, s
            pick = best
        if pick == "start":
            P, T = sp, sT
        else:
            P, T = res[pick][0], res[pick][1]
        m = (T.fold == fi)
        Tf = T[m]
        # P&L of trades opened in fold fi (entry-attributed): rebuild from the family's per-fold sim
        nested_pnl += sfp[fi] if pick == "start" else res[pick][3][fi]
        nested_T.append(Tf.assign(family=str(pick)))
        picks.append(dict(fold=fi, start=str(D.idx[a].date()), family=pick if pick == "start" else "|".join(pick)))
    nested_T = pd.concat(nested_T, ignore_index=True)
    srs = []
    for f, (pnl, T, _, _) in res.items():
        d = D.daily(pnl, D.oos0)
        srs.append(d.mean() / d.std() if d.std() > 0 else 0.0)
    nF, nV = len(fams), len(VARIANTS)
    fam_rows = []
    for f, (pnl, T, log, _) in res.items():
        st = stats(pnl, T, nF * nV, srs)
        fam_rows.append(dict(universe=f[0], sizing=f[1], pair_filter=f[2], choice=f[3], **{k: st[k] for k in (
            "trades", "net", "max_dd", "sharpe", "calmar", "win_pct", "pf", "psr", "dsr")}))
    fam_rows.sort(key=lambda r: -r["sharpe"])
    out = dict(
        generated=time.strftime("%Y-%m-%d %H:%M IST"), n_pairs=len(D.pairs), n_variants=nV, n_families=nF,
        folds=[(str(D.idx[a]), str(D.idx[min(b, D.n) - 1])) for a, b in D.folds],
        start_rule=START_RULE, risk=RISK, cost=COST, gross_per_pair=GROSS,
        start=stats(sp, sT, nV, srs), start_pairs=per_pair(sT),
        nested=stats(nested_pnl, nested_T, nF, srs), nested_strict=stats(nested_pnl, nested_T, nF * nV, srs),
        nested_picks=picks, nested_pairs=per_pair(nested_T),
        start_with_risk=stats(srp, srT, 1),
        single_shot=[dict(universe=r["universe"], sizing=r["sizing"], is_t=round(r["is_t"], 2), rule=VARIANTS[r["vi"]],
                          pick=r is ss_pick, **stats(r["pnl"], r["T"], len(ss_rows) * nV, srs)) for r in ss_rows],
        single_shot_pairs=per_pair(ss_pick["T"]),
        families=fam_rows, best_family_full_oos=fam_rows[0],
        bond_corr_now=D.bond_corr_now,
    )
    # live rules: the nested procedure's pick at 'now' (track record over all folds) + variants chosen on all data
    best, bs = None, -np.inf
    for f, (pnl, T, _, _) in res.items():
        d = D.daily(pnl, D.oos0)
        s = d.mean() / d.std() if d.std() > 0 else -np.inf
        if s > bs:
            best, bs = f, s
    out["live_family"] = dict(zip(("universe", "sizing", "pair_filter", "choice"), best))
    out["live_choices"] = live_choices(best, TR)
    out["analysis"] = [dict(pair=pid(p), sector=p[2], **{k: (round(v, 3) if isinstance(v, float) else v)
                       for k, v in (pair_stats(p, D.n) or {}).items()}) for p in D.pairs]
    out["equity"] = dict(ts=[str(D.idx[i]) for i in range(D.oos0, D.n, 7)],
                         start=np.cumsum(sp)[D.oos0::7].round(2).tolist(),
                         nested=np.cumsum(nested_pnl)[D.oos0::7].round(2).tolist(),
                         best_family=np.cumsum(res[best][0])[D.oos0::7].round(2).tolist())
    (ROOT / "results").mkdir(exist_ok=True)
    json.dump(_clean(out), open(ROOT / "results/statarb_v2.json", "w"), indent=1, default=str)
    pd.DataFrame(fam_rows).to_csv(ROOT / "results/statarb_v2_families.csv", index=False)
    nested_T.to_csv(ROOT / "results/statarb_v2_nested_trades.csv", index=False)
    sT.to_csv(ROOT / "results/statarb_v2_start_trades.csv", index=False)
    pd.DataFrame(out["analysis"]).to_csv(ROOT / "results/statarb_v2_analysis.csv", index=False)
    write_rules(out)
    print(json.dumps({k: out[k] for k in ("start", "nested", "nested_strict", "best_family_full_oos", "live_family")},
                     indent=1, default=str))
    print(f"done {time.time() - t0:.0f}s")


_G: dict = {}
_FOLD_CACHE: dict = {}


def _fam_job(f):
    return family_wf(f, _G["TR"])


def live_choices(fam, TR):
    u, sizing, filt, choice = fam
    a = D.n
    pairs = []
    for p in universe(u):
        st = pair_stats(p, a)
        if passes(st, filt):
            pairs.append(p)
    out = []
    if choice == "pooled":
        best, bs = None, -np.inf
        for vi in range(len(VARIANTS)):
            arr = [TR[(pid(p), sizing)][vi] for p in pairs]
            s = tstat(np.concatenate([t[2] for t in arr])) if arr else -np.inf
            if s > bs:
                best, bs = vi, s
        out = [dict(a=p[0], b=p[1], sector=p[2], is_t=round(bs, 2), **VARIANTS[best]) for p in pairs] if best is not None else []
    else:
        for p in pairs:
            sc = [tstat(t[2]) for t in TR[(pid(p), sizing)]]
            vi = int(np.argmax(sc))
            if sc[vi] > 2.0:
                out.append(dict(a=p[0], b=p[1], sector=p[2], is_t=round(sc[vi], 2), **VARIANTS[vi]))
    return out


def write_rules(out):
    fam = out["live_family"]
    rules = dict(
        version=1, generated=out["generated"], paper_only=True, enabled_live=False,
        source="research/statarb_v2.py nested walk-forward pick + variants chosen on all data to date",
        family=fam, bar="60m US regular-hours bars (10:30..16:00 ET closes), decided on bar close",
        gross_per_pair=GROSS, sizing=fam["sizing"], risk=dict(**RISK, max_gross=GROSS * RISK["max_open"] * 1.25,
                                                             daily_loss_kill=150.0, stale_s=180, max_slip_bps=25),
        costs=COST, pairs=out["live_choices"], start_rule=START_RULE,
        backtest=dict(start={k: out["start"][k] for k in ("trades", "net", "max_dd", "sharpe", "dsr", "psr")},
                      optimized={k: out["nested"][k] for k in ("trades", "net", "max_dd", "sharpe", "dsr", "psr")}),
    )
    json.dump(_clean(rules), open(ROOT / "results/statarb_v2_auto_rules.json", "w"), indent=1)


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if not np.isfinite(o) else float(o)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return o


if __name__ == "__main__":
    main()
