"""
Can we predict, before (or early in) a session, whether a stock will be choppy enough for the grid to make money?

Data: 18 US stocks, 1-minute bars, Feb-Dec 2023 (218 sessions). Target = that stock's grid P&L for the day
(FINAL rulebook, flat by close). Grids are flat every night, so each stock-day is an independent decision:
"run the grid on this stock today, or not".

Features use only information available at decision time:
  pre-open (09:30): yesterday's and recent intraday behaviour, the opening gap, market-wide regime, recent grid edge
  early (10:00):    the first 30 minutes of today (grid variant LATE does not trade before 10:00)
In-sample = before 2023-08-01 (all choices), out-of-sample = from 2023-08-01.
"""
import json, math, pickle, os, numpy as np
from multiprocessing import Pool
from mmbt import Cfg, Sim
from stocks_real import DATA, phases
from ablation import FINAL

SYMS = sorted(DATA); SPLIT = "2023-08-01"

def run_grid(args):
    sym, late = args
    x = DATA[sym]; ph, ds, starts = phases(x["d"])
    if late:
        ph = ph.copy()
        for a, b in zip(starts[:-1], starts[1:]): ph[a:min(a + 30, b)] = 0      # no trading before 10:00
    sim = Sim(Cfg(**FINAL), x["c"].astype(float), ph, x["h"].astype(float), x["l"].astype(float), ds).run()
    ends = starts[1:] - 1; eq = np.r_[0.0, sim.eq[ends]]; eq[-1] = sim.final_pnl
    return sym, late, np.diff(eq)

def er(c):
    path = np.abs(np.diff(c)).sum(); return abs(c[-1] - c[0]) / path if path > 0 else 0.0

def stock_features(sym):
    x = DATA[sym]; c = x["c"].astype(float); d = x["d"]
    starts = np.r_[0, np.nonzero(d[1:] != d[:-1])[0] + 1, len(d)]; n = len(starts) - 1
    S = [c[a:b] for a, b in zip(starts[:-1], starts[1:])]
    O = np.array([s[0] for s in S]); C = np.array([s[-1] for s in S])
    ER = np.array([er(s) for s in S])
    R1 = [np.diff(np.log(s[5:])) for s in S]                       # 1-min returns ex first 5 min
    RV = np.array([np.std(r) for r in R1])
    AC = np.array([np.corrcoef(r[:-1], r[1:])[0, 1] if len(r) > 10 else 0 for r in R1])
    def vr(s, k=15):
        lr = np.log(s[5:]); r1 = np.diff(lr); rk = lr[k::k] - lr[:-k:k] if len(lr) > 2 * k else np.array([0.0])
        return np.var(rk) / (k * np.var(r1)) if np.var(r1) > 0 else 1.0
    VR = np.array([vr(s) for s in S])
    ER30 = np.array([er(s[:31]) for s in S]); RNG30 = np.array([(s[:31].max() - s[:31].min()) / s[0] for s in S])
    dret = np.r_[0.0, np.diff(np.log(C))]
    f = {}
    for k in range(n):
        if k < 20: continue
        sd = np.std(dret[k - 20:k]) or 1e-4
        rvm = RV[k - 20:k].mean() or 1e-9
        f[k] = dict(
            er1=ER[k - 1], er5=ER[k - 5:k].mean(), ac5=np.nanmean(AC[k - 5:k]), vr5=VR[k - 5:k].mean(),
            rvr=RV[k - 1] / rvm, rv5r=RV[k - 5:k].mean() / rvm, gap=abs(math.log(O[k] / C[k - 1])) / sd,
            trend5=abs(math.log(C[k - 1] / C[k - 6])) / (sd * math.sqrt(5)), dvol=sd * math.sqrt(252),
            er30=ER30[k], rng30=RNG30[k] / (RV[k - 20:k].mean() * math.sqrt(30) or 1e-9),
        )
    return sym, f, [str(x) for x in (d[a] for a in starts[:-1])]

if __name__ == "__main__":
    cache = "regime_cache.pkl"
    if os.path.exists(cache): G, F, DATES = pickle.load(open(cache, "rb"))
    else:
        with Pool() as p:
            gr = p.map(run_grid, [(s, l) for s in SYMS for l in (False, True)], chunksize=1)
            fr = p.map(stock_features, SYMS)
        G = {(s, l): v for s, l, v in gr}; F = {s: f for s, f, _ in fr}; DATES = fr[0][2]
        pickle.dump((G, F, DATES), open(cache, "wb"))
    n = len(DATES); IS = np.array([d < SPLIT for d in DATES])
    # market-wide features (equal-weight cross-section of the same names) + recent grid edge per stock
    rows = []
    for k in range(20, n):
        mk = {f"mkt_{key}": float(np.mean([F[s][k][key] for s in SYMS])) for key in ("er1", "rvr", "ac5", "gap", "er30")}
        for s in SYMS:
            r = dict(F[s][k]); r.update(mk)
            g = G[(s, False)]
            r["edge5"] = float(g[k - 5:k].sum()); r["edge10"] = float(g[k - 10:k].sum()); r["edge20"] = float(g[k - 20:k].sum())
            r.update(sym=s, k=k, day=DATES[k], is_=bool(IS[k]), pnl=float(g[k]), pnl_late=float(G[(s, True)][k]))
            rows.append(r)
    feats = [k for k in rows[0] if k not in ("sym", "k", "day", "is_", "pnl", "pnl_late")]
    pickle.dump(dict(rows=rows, feats=feats, dates=DATES), open("regime_rows.pkl", "wb"))

    def rank(a): return np.argsort(np.argsort(a)).astype(float)
    def ic(x, y): return float(np.corrcoef(rank(x), rank(y))[0, 1])
    print(f"stock-days: {len(rows)}  (IS {sum(r['is_'] for r in rows)}, OOS {sum(not r['is_'] for r in rows)})")
    print(f"all-on: IS {sum(r['pnl'] for r in rows if r['is_']):.0f}  OOS {sum(r['pnl'] for r in rows if not r['is_']):.0f}   "
          f"LATE all-on: IS {sum(r['pnl_late'] for r in rows if r['is_']):.0f}  OOS {sum(r['pnl_late'] for r in rows if not r['is_']):.0f}")
    print(f"{'feature':12s} {'IC IS':>7s} {'IC OOS':>7s} | quintile mean P&L IS (low->high)              | OOS (low->high)")
    res = {}
    for ft in feats:
        tgt = "pnl_late" if ft in ("er30", "rng30", "mkt_er30") else "pnl"
        out = {}
        for lab, m in (("IS", True), ("OOS", False)):
            sub = [r for r in rows if r["is_"] == m]; x = np.array([r[ft] for r in sub], float); y = np.array([r[tgt] for r in sub])
            x = np.nan_to_num(x); q = np.quantile(x, [0.2, 0.4, 0.6, 0.8]); b = np.searchsorted(q, x)
            out[lab] = dict(ic=ic(x, y), quint=[float(y[b == i].mean()) for i in range(5)])
        res[ft] = out
        print(f"{ft:12s} {out['IS']['ic']:7.3f} {out['OOS']['ic']:7.3f} | " + " ".join(f"{v:7.2f}" for v in out["IS"]["quint"]) + " | " + " ".join(f"{v:7.2f}" for v in out["OOS"]["quint"]))
    json.dump(res, open("regime_ic.json", "w"))
