"""
Walk-forward SELF-TUNING engine on real US-stock minute data (out-of-sample).

Every REOPT sessions, for each ticker independently:
  1. replay the trailing LOOKBACK sessions with each candidate parameter set
  2. score each set on that window (PnL, consistency)
  3. trade the NEXT REOPT sessions with the best set -- or sit out if no set had an edge
Every traded day is out-of-sample: the parameters were chosen only from earlier days.
"""
import pickle, json, math, sys, itertools, numpy as np
from multiprocessing import Pool
from mmbt import Cfg, Sim
from stocks_real import DATA, STEP, COST, phases

LOOKBACK, REOPT = 20, 10
BASE = dict(mode="skew", auto=True, notional_step=STEP, unwind=True, stop_spacings=6, **COST)
GRID = [dict(BASE, k_spacing=k, cap_steps=cap, cap_steps_trend=max(2, cap//2), skew=sk)
        for k, cap, sk in itertools.product([0.75, 1.25, 2.0, 3.0], [3, 6], [1, 3])]
FIXED_H = dict(BASE, skew=2)

def segment(x, ph_all, starts, kw, a, b):
    """Daily PnL for sessions a..b-1 (session a-1 is loaded as warm-up history, no trading)."""
    i0, i1 = starts[a-1], starts[b]
    ph = ph_all[i0:i1].copy(); w = starts[a]-i0; ph[:w-1] = 0; ph[w-1] = 4   # warm-up day: no quoting, keep its close marker
    ds = np.zeros(i1-i0, dtype=np.int64)
    loc = starts[a-1:b+1] - i0
    for s0, s1 in zip(loc[:-1], loc[1:]): ds[s0:s1] = s0
    sim = Sim(Cfg(**kw), x["c"][i0:i1].astype(float), ph, x["h"][i0:i1].astype(float), x["l"][i0:i1].astype(float), ds).run()
    ends = loc[2:] - 1                                          # last bar of sessions a..b-1
    eq = np.r_[0.0, sim.eq[ends]]; eq[-1] = sim.final_pnl
    return np.diff(eq), sim

def score(d):
    s = d.std()
    return d.sum(), (d.mean()/s*math.sqrt(len(d)) if s > 0 else 0.0)

def run_ticker(sym):
    x = DATA[sym]; ph, _, starts = phases(x["d"]); nd = len(starts)-1
    oos_self, oos_fixed, choices = [], [], []
    for a in range(LOOKBACK+1, nd, REOPT):
        b = min(a+REOPT, nd)
        best = None
        for gi, kw in enumerate(GRID):
            d, _ = segment(x, ph, starts, kw, a-LOOKBACK, a)
            tot, t = score(d)
            if best is None or tot > best[1]: best = (gi, tot, t)
        gi, tot, t = best
        trade = tot > 0 and t > 0.5
        if trade:
            d, sim = segment(x, ph, starts, GRID[gi], a, b)
        else:
            d = np.zeros(b-a)
        f, _ = segment(x, ph, starts, FIXED_H, a, b)
        oos_self += d.tolist(); oos_fixed += f.tolist()
        g = GRID[gi]
        choices.append(dict(day=a, trade=bool(trade), k=g["k_spacing"], cap=g["cap_steps"], skew=g["skew"],
                            is_pnl=round(float(tot), 1), is_t=round(float(t), 2), oos=round(float(d.sum()), 1)))
    return dict(sym=sym, self=oos_self, fixed=oos_fixed, choices=choices,
                dates=[str(x["d"][starts[i]]) for i in range(LOOKBACK+1, nd)])

if __name__ == "__main__":
    syms = sorted(DATA)
    with Pool() as p: res = p.map(run_ticker, syms, chunksize=1)
    json.dump(res, open("wf.json", "w"))
    S = np.array([r["self"] for r in res]); F = np.array([r["fixed"] for r in res])
    for name, M in [("SELF-TUNING (walk-forward)", S), ("Fixed AUTO formula (H)", F)]:
        d = M.sum(0); sh = d.mean()/d.std()*math.sqrt(252)
        print(f"{name:28s} total {M.sum():9.0f}  names+ {int((M.sum(1)>0).sum())}/18  worstDay {d.min():7.0f}  posDays {100*(d>0).mean():4.0f}%  sharpe {sh:5.2f}")
    for r in res:
        tr = sum(c["trade"] for c in r["choices"])
        print(f"  {r['sym']:6s} self {sum(r['self']):8.0f}  fixed {sum(r['fixed']):8.0f}  traded {tr}/{len(r['choices'])} blocks  "
              f"k-choices {[c['k'] for c in r['choices'] if c['trade']]}")
