import sys, json, time
import numpy as np
from mmbt import Cfg, Sim, metrics, scenarios, real_sol

R = dict(mode="skew", q_max=5, skew=2, trend_k=1.0)
STRATS = {
    "A. Current bot":                 dict(mode="current"),
    "B. Current + 80% long hedge":    dict(mode="current", hedge="long80"),
    "C. Current + 2-sided hedge band": dict(mode="current", hedge="band", hedge_band=5),
    "D. Hard cap only (5 steps)":     dict(mode="skew", q_max=5, skew=0),
    "E. Cap + inventory skew":        dict(R),
    "F. Cap + skew + trend filter":   dict(R, trend_filter=True),
    "G. F + stop/age unwind":         dict(R, trend_filter=True, unwind=True, stop_spacings=6),
    "H. AUTO engine":                 dict(mode="skew", auto=True, skew=2, unwind=True, stop_spacings=6),
}

def run_all(seeds=6, days=7, real_seeds=3):
    res = {}       # scenario -> strat -> list of metric dicts
    curves = {}    # one example path per scenario for charts
    for s in range(seeds):
        rng = np.random.default_rng(1000+s)
        for name, path in scenarios(rng, days).items():
            for sname, kw in STRATS.items():
                sim = Sim(Cfg(**kw), path).run()
                res.setdefault(name, {}).setdefault(sname, []).append(metrics(sim))
                if s == 0:
                    curves.setdefault(name, {"price": path[::30].round(3).tolist()})[sname] = dict(
                        q=sim.qs[::30].round(2).tolist(), eq=sim.eq[::30].round(2).tolist())
        print("seed", s, "done", flush=True)
    for s in range(real_seeds):
        rng = np.random.default_rng(5000+s)
        path = real_sol(rng)
        for sname, kw in STRATS.items():
            sim = Sim(Cfg(**kw), path).run()
            res.setdefault("Real SOL 90d (Sep-Dec 2026)", {}).setdefault(sname, []).append(metrics(sim))
            if s == 0:
                curves.setdefault("Real SOL 90d (Sep-Dec 2026)", {"price": path[::240].round(3).tolist()})[sname] = dict(
                    q=sim.qs[::240].round(2).tolist(), eq=sim.eq[::240].round(2).tolist())
        print("real", s, "done", flush=True)
    return res, curves

def agg(lst):
    out = {}
    for k in lst[0]:
        v = [d[k] for d in lst if d[k] is not None]
        out[k] = round(float(np.mean(v)), 2) if v else None
    p = [d["pnl"] for d in lst]
    out["pnl_sd"] = round(float(np.std(p)), 1); out["pnl_min"] = round(float(np.min(p)), 1)
    out["win"] = round(100*float(np.mean(np.array(p) > 0)))
    return out

if __name__ == "__main__":
    seeds = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    t0 = time.time()
    res, curves = run_all(seeds=seeds)
    summary = {sc: {st: agg(v) for st, v in d.items()} for sc, d in res.items()}
    json.dump(dict(summary=summary, curves=curves), open("results.json", "w"))
    for sc, d in summary.items():
        print("\n==", sc)
        print(f"{'strategy':30s} {'PnL':>8s} {'maxInv':>7s} {'avgInv':>7s} {'net':>5s} {'%big':>5s} {'flatH':>6s} {'stuckH':>7s} {'maxDD':>8s} {'fills':>6s} {'tkr':>4s}")
        for st, m in d.items():
            print(f"{st:30s} {m['pnl']:8.1f} {m['max_inv']:7.1f} {m['avg_inv']:7.2f} {m['max_net']:5.1f} {m['pct_big']:5.1f} {str(m['flat_hrs']):>6s} {m['stuck_hrs']:7.1f} {m['maxdd']:8.1f} {m['fills']:6.0f} {m['taker']:4.0f}")
    print("elapsed", round(time.time()-t0, 1))
