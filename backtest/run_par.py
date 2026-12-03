import json, sys, numpy as np
from multiprocessing import Pool
from mmbt import Cfg, Sim, metrics, scenarios, real_sol
from run import STRATS, agg

def syn(seed):
    rng = np.random.default_rng(1000+seed); out=[]; curves={}
    for name, path in scenarios(rng).items():
        if seed == 0: curves[name] = {"price": path[::30].round(3).tolist()}
        for st, kw in STRATS.items():
            sim = Sim(__import__("mmbt").Cfg(**kw), path).run(); out.append((name, st, metrics(sim)))
            if seed == 0: curves[name][st] = dict(q=sim.qs[::30].round(2).tolist(), eq=sim.eq[::30].round(1).tolist())
    return out, curves

def real(seed):
    rng = np.random.default_rng(5000+seed); path = real_sol(rng); out=[]; curves={}
    name = "Real SOL path, 90d (101 -> 68)"
    if seed == 0: curves[name] = {"price": path[::240].round(3).tolist()}
    for st, kw in STRATS.items():
        sim = Sim(Cfg(**kw), path).run(); out.append((name, st, metrics(sim)))
        if seed == 0: curves[name][st] = dict(q=sim.qs[::240].round(2).tolist(), eq=sim.eq[::240].round(1).tolist())
    return out, curves

if __name__ == "__main__":
    n = int(sys.argv[1])
    with Pool() as pool:
        parts = pool.map(syn, range(n)) + pool.map(real, range(4))
    rows=[]; curves={}
    for o,c in parts: rows+=o; curves.update(c)
    res={}
    for sc,st,m in rows: res.setdefault(sc,{}).setdefault(st,[]).append(m)
    summary={sc:{st:agg(v) for st,v in d.items()} for sc,d in res.items()}
    json.dump(dict(summary=summary, curves=curves, n_seeds=n), open("results.json","w"))
    for sc,d in summary.items():
        print("\n==",sc)
        for st,m in d.items():
            print(f"{st:34s} pnl {m['pnl']:8.1f} sd {m['pnl_sd']:6.1f} min {m['pnl_min']:7.1f} win {m['win']:3.0f}% maxInv {m['max_inv']:5.1f} avgInv {m['avg_inv']:5.2f} net {m['max_net']:5.1f} flatH {str(m['flat_hrs']):>5s} stuck {m['stuck_hrs']:6.1f} dd {m['maxdd']:8.1f} fills {m['fills']:6.0f} tkr {m['taker']:4.0f}")
