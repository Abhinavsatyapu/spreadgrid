import json, math, itertools, numpy as np
from multiprocessing import Pool
from mmbt import Cfg, Sim
from stocks_real import DATA, STEP, phases
from ablation import FINAL
SYMS = sorted(DATA); SPLIT = "2023-08-01"

def job(args):
    sym, kw = args
    x = DATA[sym]; ph, ds, starts = phases(x["d"]); c = x["c"].astype(float)
    sim = Sim(Cfg(**kw), c, ph, x["h"].astype(float), x["l"].astype(float), ds).run()
    ends = starts[1:] - 1; eq = np.r_[0.0, sim.eq[ends]]; eq[-1] = sim.final_pnl
    hold = np.zeros(len(starts) - 1)     # what simply holding the core from its purchase to the flatten would have made
    for (t, p, qb) in sim.base_log:
        k = np.searchsorted(starts, t, side="right") - 1; b = starts[k + 1]
        pe = c[b - 5]; hold[k] = qb * ((pe - 0.01) - (p + 0.01)) - qb * (p + pe) * 0.00003
    return np.diff(eq), hold, sim.n_trendoff

def evaluate(pool, kw):
    res = pool.map(job, [(s, kw) for s in SYMS], chunksize=1)
    D = np.array([r[0] for r in res]); H = np.array([r[1] for r in res]); port = D.sum(0); hp = H.sum(0)
    dates = [str(DATA["AAPL"]["d"][i]) for i in phases(DATA["AAPL"]["d"])[2][:-1]]; IS = np.array([d < SPLIT for d in dates])
    def st(m):
        d = port[m]; eq = np.cumsum(d)
        return dict(total=float(d.sum()), hold=float(hp[m].sum()), grid=float(d.sum() - hp[m].sum()), sharpe=float(d.mean()/d.std()*math.sqrt(252)) if d.std() else 0,
                    worst=float(d.min()), maxdd=float((eq - np.maximum.accumulate(eq)).min()), names=int((D[:, m].sum(1) > 0).sum()))
    return dict(IS=st(IS), OOS=st(~IS), offs=int(sum(r[2] for r in res)))

def line(n, e):
    i, o = e["IS"], e["OOS"]
    return f"{n:44s} IS {i['total']:7.0f} (grid {i['grid']:7.0f} hold {i['hold']:7.0f}) | OOS {o['total']:7.0f} (grid {o['grid']:7.0f} hold {o['hold']:7.0f}) sh {o['sharpe']:5.2f} dd {o['maxdd']:6.0f} n+ {o['names']:2d} | offs {e['offs']}"

if __name__ == "__main__":
    out = {}
    with Pool() as p:
        def run(n, kw): e = evaluate(p, kw); out[n] = dict(kw={k: v for k, v in kw.items()}, **e); print(line(n, e), flush=True); return e
        run("FINAL (deployed)", FINAL)
        best = None
        for thr, win, flat in itertools.product([0.35, 0.45, 0.55, 0.65], [30, 60, 120], [False, True]):
            e = run(f"trend-off ER>{thr} over {win}m{' +flatten' if flat else ''}", dict(FINAL, trend_off=thr, trend_off_win=win, trend_off_flat=flat))
            if best is None or e["IS"]["total"] > best[1]["IS"]["total"]: best = ((thr, win, flat), e)
        out["best_trend_off"] = best[0]; print(">> best trend-off on IS:", best[0], flush=True)
        run("FINAL long-only", dict(FINAL, long_only=True))
        for b in (1, 2, 3):
            run(f"core {b} steps, long-only grid around it", dict(FINAL, long_only=True, base_steps=b))
            run(f"core {b} steps, long/short grid around it", dict(FINAL, base_steps=b))
    json.dump(out, open("regime_rules.json", "w"))
