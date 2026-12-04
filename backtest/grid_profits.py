"""Split grid P&L into: spread captured on round trips closed by the grid's own limit orders,
versus losses on inventory closed at market (unwind, stop, end-of-day flatten), and fees. FIFO matching."""
import json, numpy as np
from collections import deque
from multiprocessing import Pool
from mmbt import Cfg, Sim
from stocks_real import DATA, phases
from options_bt import FINAL, NOSTOP, SYMS, IS, DATES

def run(args):
    sym, name, kw = args
    x = DATA[sym]; ph, ds, starts = phases(x["d"])
    sim = Sim(Cfg(**kw), x["c"].astype(float), ph, x["h"].astype(float), x["l"].astype(float), ds); sim.trades = []
    sim.run()
    day_of = np.searchsorted(starts, np.arange(len(x["c"])), side="right") - 1
    nd = len(starts) - 1
    A = {k: np.zeros(nd) for k in ("rt_profit", "rt_n", "rt_win", "exit_pnl", "exit_n", "fees")}
    lots = deque()   # (sign, px, qty)
    for (t, sgn, px, qty, taker, fee) in sim.trades:
        d = day_of[min(t, len(day_of)-1)]; A["fees"][d] += fee; rem = qty
        while rem > 1e-9 and lots and lots[0][0] != sgn:
            s0, p0, q0 = lots[0]; m = min(q0, rem)
            pnl = (px - p0) * m * s0
            if taker: A["exit_pnl"][d] += pnl; A["exit_n"][d] += m / q0 if q0 else 0
            else:
                A["rt_profit"][d] += pnl; A["rt_n"][d] += m / q0 if q0 else 0; A["rt_win"][d] += pnl > 0
            rem -= m
            if m >= q0 - 1e-9: lots.popleft()
            else: lots[0] = (s0, p0, q0 - m)
        if rem > 1e-9: lots.append((sgn, px, rem))
    ends = starts[1:] - 1; eq = np.r_[0.0, sim.eq[ends]]; eq[-1] = sim.final_pnl
    A["net"] = np.diff(eq)
    return sym, name, {k: v.tolist() for k, v in A.items()}

if __name__ == "__main__":
    V = {"FINAL": FINAL, "NOSTOP": NOSTOP, "TOUCH": dict(FINAL, fill_through=0.0)}
    with Pool() as p: res = p.map(run, [(s, n, kw) for n, kw in V.items() for s in SYMS], chunksize=1)
    out = {}
    for s, n, a in res: out.setdefault(n, {})[s] = a
    json.dump(out, open("grid_profits.json", "w"))
    for n in V:
        for lab, m in (("FULL", np.ones(len(IS), bool)), ("IS", IS), ("OOS", ~IS)):
            t = {k: sum(np.array(out[n][s][k])[m].sum() for s in SYMS) for k in ("rt_profit", "rt_n", "rt_win", "exit_pnl", "exit_n", "fees", "net")}
            print(f"{n:6s} {lab:4s} roundtrip {t['rt_profit']:9.0f} (n {t['rt_n']:7.0f}) exits {t['exit_pnl']:9.0f} (n {t['exit_n']:6.0f}) fees {t['fees']:6.0f} net {t['net']:8.0f} check {t['rt_profit']+t['exit_pnl']-t['fees']:8.0f}")
