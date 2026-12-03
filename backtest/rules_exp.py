"""
Rulebook experiment on real 1-minute data (18 stocks, 2023).
In-sample (IS) = sessions before 2023-08-01, out-of-sample (OOS) = from 2023-08-01.
Stage 1: choose trend-asymmetry settings on IS.
Stage 2: add each desk risk rule on top; keep it only if IS total PnL improves.
Stage 3: report IS and OOS for the final rulebook vs. baselines (OOS never used for choices).
"""
import json, math, sys, itertools, numpy as np, pickle
from multiprocessing import Pool
from mmbt import Cfg, Sim
from stocks_real import DATA, STEP, COST, phases

SPLIT = "2023-08-01"
SYMS = sorted(DATA)
H = dict(mode="skew", auto=True, skew=2, unwind=True, stop_spacings=6, notional_step=STEP, **COST)

def run(args):
    sym, kw = args
    x = DATA[sym]; ph, ds, starts = phases(x["d"])
    sim = Sim(Cfg(**kw), x["c"].astype(float), ph, x["h"].astype(float), x["l"].astype(float), ds).run()
    ends = starts[1:]-1; eq = np.r_[0.0, sim.eq[ends]]; eq[-1] = sim.final_pnl
    invd = np.abs(sim.qs*x["c"])
    durs, st = [], None
    for i, v in enumerate(invd):
        if st is None and v >= 2*STEP: st = i
        elif st is not None and v <= 0.5*STEP: durs.append(i-st); st = None
    return dict(daily=np.diff(eq).tolist(), max_inv=float(invd.max()), ttf=float(np.mean(durs)) if durs else None,
                fills=sim.n_fills, taker=sim.n_taker, tox=sim.n_tox, vol=sim.n_vol, daystop=sim.n_daystop)

DATES = [str(DATA["AAPL"]["d"][i]) for i in phases(DATA["AAPL"]["d"])[2][:-1]]
IS = np.array([d < SPLIT for d in DATES])

def evaluate(pool, kw):
    res = pool.map(run, [(s, kw) for s in SYMS], chunksize=1)
    D = np.array([r["daily"] for r in res])          # 18 x sessions
    port = D.sum(0)
    def stats(mask):
        d = port[mask]; per = D[:, mask].sum(1)
        return dict(total=float(d.sum()), worst=float(d.min()), pos=float((d > 0).mean()*100),
                    sharpe=float(d.mean()/d.std()*math.sqrt(252)) if d.std() else 0.0, names=int((per > 0).sum()))
    tt = [r["ttf"] for r in res if r["ttf"]]
    return dict(IS=stats(IS), OOS=stats(~IS), max_inv=max(r["max_inv"] for r in res), ttf=float(np.mean(tt)) if tt else None,
                fills=float(np.mean([r["fills"] for r in res]))/len(DATES), tox=sum(r["tox"] for r in res),
                vol=sum(r["vol"] for r in res), daystop=sum(r["daystop"] for r in res),
                per=dict(zip(SYMS, D.sum(1).round(0).tolist())), port=port.round(1).tolist())

def line(name, e):
    i, o = e["IS"], e["OOS"]
    return (f"{name:46s} IS {i['total']:8.0f} (worst {i['worst']:6.0f}, sh {i['sharpe']:5.2f}) | "
            f"OOS {o['total']:8.0f} (worst {o['worst']:6.0f}, sh {o['sharpe']:5.2f}, names+ {o['names']:2d}) | ttf {e['ttf'] or 0:4.0f}m fills/d {e['fills']:5.1f}")

if __name__ == "__main__":
    out = {"dates": DATES, "split": SPLIT, "runs": {}}
    with Pool() as pool:
        base = evaluate(pool, H); out["runs"]["H. AUTO baseline"] = dict(kw=H, **base); print(line("H. AUTO baseline", base), flush=True)
        # ---------- stage 1: trend asymmetry ----------
        best = ("H. AUTO baseline", H, base)
        for ts, tz, tw in itertools.product([0.5, 1.0, 2.0], [0.5, 1.0], [0.0, 1.0]):
            kw = dict(H, trend_skew=ts, trend_size=tz, trend_widen=tw)
            name = f"T skew{ts} size{tz} widen{tw}"
            e = evaluate(pool, kw); out["runs"][name] = dict(kw=kw, **e); print(line(name, e), flush=True)
            if e["IS"]["total"] > best[2]["IS"]["total"]: best = (name, kw, e)
        print(">> stage 1 pick:", best[0], flush=True)
        # ---------- stage 2: desk rules, greedy on IS ----------
        rules = [("toxic 3/10m", dict(tox_n=3, tox_win=10, tox_cool=15)),
                 ("toxic 2/5m", dict(tox_n=2, tox_win=5, tox_cool=10)),
                 ("vol-spike 4x", dict(vol_k=4.0, vol_cool=5)),
                 ("vol-spike 6x", dict(vol_k=6.0, vol_cool=5)),
                 ("open x1.5 (30m)", dict(open_mult=1.5, open_min=30)),
                 ("day-stop 3", dict(day_stop=3.0)),
                 ("day-stop 6", dict(day_stop=6.0)),
                 ("no hard trend gate", dict(trend_gate=False))]
        cur_name, cur_kw, cur_e = best
        for rn, rk in rules:
            kw = dict(cur_kw, **rk); name = cur_name + " + " + rn
            e = evaluate(pool, kw); out["runs"][name] = dict(kw=kw, **e); print(line(name, e), flush=True)
            if e["IS"]["total"] > cur_e["IS"]["total"]:
                cur_name, cur_kw, cur_e = name, kw, e; print("   kept", flush=True)
        out["final"] = cur_name; print(">> FINAL RULEBOOK:", cur_name, flush=True)
        # ---------- stage 3: long-only version + references ----------
        for name, kw in [("FINAL long-only", dict(cur_kw, long_only=True)), ("H long-only", dict(H, long_only=True)),
                         ("FINAL with touch fills", dict(cur_kw, fill_through=0.0)), ("H with touch fills", dict(H, fill_through=0.0))]:
            e = evaluate(pool, kw); out["runs"][name] = dict(kw=kw, **e); print(line(name, e), flush=True)
    json.dump(out, open("rules_exp.json", "w"))
