import json, math, numpy as np
from multiprocessing import Pool
from mmbt import Cfg, Sim, metrics, piecewise

def vol_spike(n, rng, p0, sig):
    s = np.full(n-1, sig); s[int(n*0.4):int(n*0.65)] *= 3
    return p0*np.exp(np.concatenate([[0], np.cumsum(rng.normal(-0.5*s*s, s))]))

TICKERS = {  # name: (p0, daily vol, tick)
    "Small-cap alt  $2, 8%/day":  (2.0,   0.08, 0.0001),
    "SOL-like     $100, 4%/day":  (100.0, 0.04, 0.01),
    "ETH-like    $3000, 3%/day":  (3000.0, 0.03, 0.01),
}
def paths(rng, p0, dv):
    n = 7*1440; sig = dv/math.sqrt(1440)
    return {
        "chop -> dump -> bounce": piecewise(n, rng, [(0.4, p0), (0.7, 0.85*p0), (1.0, 0.95*p0)], sig=sig, p0=p0),
        "vol spike x3 (random walk)": vol_spike(n, rng, p0, sig),
    }
def strats(p0, tick):
    fixed = dict(spacing=0.5, target=0.5, qty=100/p0, tick=tick, distance=10)   # tuned once for SOL @ $100
    return {
        "A. Current bot (SOL-tuned params)": dict(fixed, mode="current"),
        "F. Cap+skew+trend (SOL-tuned)":     dict(fixed, mode="skew", q_max=5*100/p0, skew=2, trend_filter=True, trend_k=1.0),
        "H. AUTO engine":                    dict(mode="skew", auto=True, skew=2, unwind=True, stop_spacings=6, tick=tick),
    }
def job(seed):
    out = []
    for tk, (p0, dv, tick) in TICKERS.items():
        rng = np.random.default_rng(777+seed)
        for pn, path in paths(rng, p0, dv).items():
            for st, kw in strats(p0, tick).items():
                sim = Sim(Cfg(**kw), path).run(); m = metrics(sim)
                inv_usd = np.abs(sim.qs*path)
                m.update(max_inv_usd=round(float(inv_usd.max())), avg_inv_usd=round(float(inv_usd.mean())),
                         pnl_bps=round(1e4*m["pnl"]/1000, 1), spacing=round(sim.c.spacing, 5))
                out.append((tk, pn, st, m))
    return out
if __name__ == "__main__":
    with Pool() as pool: rows = [r for x in pool.map(job, range(10)) for r in x]
    res = {}
    for tk, pn, st, m in rows: res.setdefault(tk, {}).setdefault(pn, {}).setdefault(st, []).append(m)
    summ = {tk: {pn: {st: {k: round(float(np.mean([m[k] for m in v if m[k] is not None])), 2) if any(m[k] is not None for m in v) else None
                           for k in v[0]} for st, v in d2.items()} for pn, d2 in d.items()} for tk, d in res.items()}
    for tk, d in summ.items():
        for pn, d2 in d.items():
            for st, m in d2.items():
                m["pnl_min"] = round(min(x["pnl"] for x in res[tk][pn][st]), 1)
    json.dump(summ, open("tickers.json", "w"))
    for tk, d in summ.items():
        print("\n####", tk)
        for pn, d2 in d.items():
            print("  --", pn)
            for st, m in d2.items():
                print(f"   {st:36s} pnl {m['pnl']:8.1f} worst {m['pnl_min']:8.1f} maxInv$ {m['max_inv_usd']:7.0f} avgInv$ {m['avg_inv_usd']:6.0f} dd {m['maxdd']:8.1f} fills {m['fills']:6.0f} fees {m['fees']:6.1f}")
