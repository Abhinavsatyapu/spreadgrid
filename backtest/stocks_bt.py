"""US-stock session backtest: 390-min sessions, overnight gaps, DAY orders."""
import json, math, numpy as np
from multiprocessing import Pool
from mmbt import Cfg, Sim, metrics

D, M = 20, 390
SIG = 0.02/math.sqrt(M)          # 2 %/day intraday vol for a ~$200 large cap

def make(rng, drift_days, gap_sd=0.012, shock=None, ou=False):
    px = []; ph = []; p = 200.0
    for d in range(D):
        if d > 0:
            g = rng.normal(0, gap_sd) + (shock[1] if shock and d == shock[0] else 0)
            p *= math.exp(g)
        x = 0.0; mu = drift_days[d]/M
        for m in range(M):
            e = rng.normal(mu, SIG)
            if ou: x = x*(1-math.log(2)/90) + e; q = p*math.exp(x)
            else: x += e; q = p*math.exp(x)
            px.append(q)
            ph.append(0 if m < 5 else 4 if m == M-1 else 3 if m >= M-5 else 2 if m >= M-20 else 1)
        p = px[-1]
    return np.array(px), np.array(ph)

def scen(rng):
    z = [0.0]*D
    return {
        "Range-bound (intraday mean reversion)": make(rng, z, ou=True),
        "Random walk + overnight gaps":           make(rng, z),
        "Downtrend -10% over a month":            make(rng, [-0.005]*D),
        "Uptrend +10% over a month":              make(rng, [0.005]*D),
        "Earnings gap -8% on day 10":             make(rng, z, shock=(10, -0.08)),
    }

FIX = dict(spacing=0.40, target=0.40, qty=10, distance=10, maker_fee=0.00003, taker_fee=0.00003)
STR = {
    "A. Current bot logic (holds overnight)": dict(FIX, mode="current"),
    "H. AUTO, long-only, flat by close":       dict(mode="skew", auto=True, skew=2, unwind=True, stop_spacings=6,
                                                    notional_step=2000, long_only=True, maker_fee=0.00003, taker_fee=0.00003),
    "H2. AUTO, long/short, flat by close":     dict(mode="skew", auto=True, skew=2, unwind=True, stop_spacings=6,
                                                    notional_step=2000, maker_fee=0.00003, taker_fee=0.00003),
}

def job(seed):
    rng = np.random.default_rng(42+seed); out = []
    for name, (path, ph) in scen(rng).items():
        for st, kw in STR.items():
            sim = Sim(Cfg(**kw), path, ph).run(); m = metrics(sim, big=50, flat=10)
            inv = np.abs(sim.qs*path)
            on = np.abs(sim.qs[ph == 4]*path[ph == 4])
            m.update(max_inv_usd=float(inv.max()), overnight_usd=float(on.mean()), spacing=sim.c.spacing)
            out.append((name, st, m))
    return out

if __name__ == "__main__":
    with Pool() as p: rows = [r for x in p.map(job, range(16)) for r in x]
    res = {}
    for sc, st, m in rows: res.setdefault(sc, {}).setdefault(st, []).append(m)
    summ = {}
    for sc, d in res.items():
        print("\n==", sc); summ[sc] = {}
        for st, v in d.items():
            pn = [x["pnl"] for x in v]
            a = dict(pnl=round(float(np.mean(pn)), 1), worst=round(float(np.min(pn)), 1), sd=round(float(np.std(pn)), 1),
                     max_inv_usd=round(float(np.mean([x["max_inv_usd"] for x in v]))),
                     overnight_usd=round(float(np.mean([x["overnight_usd"] for x in v]))),
                     maxdd=round(float(np.mean([x["maxdd"] for x in v])), 1),
                     fills=round(float(np.mean([x["fills"] for x in v]))),
                     spacing=round(float(np.mean([x["spacing"] for x in v])), 3))
            summ[sc][st] = a
            print(f"  {st:40s} pnl {a['pnl']:8.1f} worst {a['worst']:8.1f} sd {a['sd']:7.1f} maxInv$ {a['max_inv_usd']:7d} overnight$ {a['overnight_usd']:7d} dd {a['maxdd']:8.1f} fills {a['fills']:5d}")
    json.dump(summ, open("stocks.json", "w"))
