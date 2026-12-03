"""Real US-stock backtest: 18 S&P 500 names, 1-minute bars, Feb-Dec 2023 (218 sessions)."""
import pickle, json, math, sys, numpy as np
from multiprocessing import Pool
from mmbt import Cfg, Sim

DATA = pickle.load(open("us18.pkl", "rb"))
STEP = 2000.0      # $ per order step
COST = dict(maker_fee=0.00003, taker_fee=0.00003, taker_slip=0.01, fill_through=0.01, tick=0.01)

def phases(d):
    n = len(d); ph = np.ones(n, dtype=np.int8); ds = np.zeros(n, dtype=np.int64)
    starts = np.r_[0, np.nonzero(d[1:] != d[:-1])[0] + 1, n]
    for a, b in zip(starts[:-1], starts[1:]):
        m = b - a; k = np.arange(m)
        p = np.ones(m, dtype=np.int8)
        p[k < 5] = 0; p[k >= m-20] = 2; p[k >= m-5] = 3; p[m-1] = 4
        ph[a:b] = p; ds[a:b] = a
    return ph, ds, starts

def fixed_spacing(x):
    c = x["c"][:5*390]; r = np.diff(np.log(c)); return max(0.01, round(float(np.std(r))*c[-1]*math.sqrt(30), 2))

AUTO = dict(mode="skew", auto=True, skew=2, unwind=True, stop_spacings=6, notional_step=STEP, **COST)
def strategies(x):
    p0 = x["c"][0]; sp = fixed_spacing(x); q = max(1, round(STEP/p0))
    fixed = dict(spacing=sp, target=sp, qty=q, distance=round(0.05*p0, 2), **COST)
    return {
      "A. Current logic (holds overnight)":   dict(fixed, mode="current"),
      "A2. Current logic + flat by close":    dict(fixed, mode="current", session_flat=True),
      "D. AUTO params, cap only":             dict(AUTO, skew=0, widen=0, size_up=0, unwind=False, trend_t=99),
      "E. AUTO params, cap + skew":           dict(AUTO, unwind=False, trend_t=99),
      "H. AUTO (long/short)":                 dict(AUTO),
      "H-LO. AUTO long-only":                 dict(AUTO, long_only=True),
      "H-FAST. AUTO, fastest to zero":        dict(AUTO, skew=4, cap_steps=3, cap_steps_trend=2, size_up=2, stop_spacings=4, max_age_min=60, unwind_every=5, unwind_frac=0.34),
      "H (touch fills, optimistic)":          dict(AUTO, fill_through=0.0),
    }

def job(args):
    sym, sname = args
    x = DATA[sym]; ph, ds, starts = phases(x["d"])
    kw = strategies(x)[sname]
    sim = Sim(Cfg(**kw), x["c"].astype(float), ph, x["h"].astype(float), x["l"].astype(float), ds).run()
    px = x["c"]; invd = np.abs(sim.qs*px)
    # daily PnL from equity at each session's last bar
    ends = starts[1:]-1; eq_end = np.r_[0.0, sim.eq[ends]]
    eq_end[-1] = sim.final_pnl   # last day includes the final close-out
    daily = np.diff(eq_end)
    # time-to-flat: |inv| >= 2 steps -> back to <= 0.5 step (minutes)
    durs, st = [], None
    for i, v in enumerate(invd):
        if st is None and v >= 2*STEP: st = i
        elif st is not None and v <= 0.5*STEP: durs.append(i-st); st = None
    peak = np.maximum.accumulate(sim.eq); dd = float((sim.eq-peak).min())
    ov = invd[ends]
    return dict(sym=sym, strat=sname, pnl=float(sim.final_pnl), fees=float(sim.fees), daily=daily.round(2).tolist(),
                max_inv=float(invd.max()), avg_inv=float(invd.mean()), overnight=float(ov.mean()), max_overnight=float(ov.max()),
                ttf_mean=float(np.mean(durs)) if durs else None, ttf_p90=float(np.percentile(durs, 90)) if durs else None,
                n_exc=len(durs), maxdd=dd, fills=sim.n_fills, taker=sim.n_taker, spacing=float(sim.c.spacing))

if __name__ == "__main__":
    syms = sorted(DATA); names = list(strategies(DATA[syms[0]]))
    jobs = [(s, n) for s in syms for n in names]
    with Pool() as pool: res = pool.map(job, jobs, chunksize=1)
    json.dump(res, open("stocks_real.json", "w"))
    for n in names:
        R = [r for r in res if r["strat"] == n]
        d = np.array([r["daily"] for r in R]).sum(0)          # portfolio daily PnL (18 names)
        sh = d.mean()/d.std()*math.sqrt(252) if d.std() else 0
        tt = [r["ttf_mean"] for r in R if r["ttf_mean"]]
        print(f"{n:38s} total {sum(r['pnl'] for r in R):10.0f}  win-names {sum(r['pnl']>0 for r in R):2d}/18  "
              f"worstDay {d.min():8.0f}  posDays {100*(d>0).mean():4.0f}%  sharpe {sh:5.2f}  maxInv$ {max(r['max_inv'] for r in R):8.0f}  "
              f"overnight$ {np.mean([r['overnight'] for r in R]):7.0f}  ttf {np.mean(tt) if tt else 0:6.0f}m  fills/d {np.mean([r['fills'] for r in R])/218:5.1f}")
