import numpy as np, json, pickle
from multiprocessing import Pool
from mmbt import Cfg, Sim
from stocks_real import DATA, phases
from ablation import FINAL
SYMS = sorted(DATA); SPLIT = "2023-08-01"
def run(sym):
    x = DATA[sym]; ph, ds, starts = phases(x["d"]); c = x["c"].astype(float)
    sim = Sim(Cfg(**FINAL), c, ph, x["h"].astype(float), x["l"].astype(float), ds); sim.trades = []; sim.run()
    nd = len(starts) - 1; day_of = np.searchsorted(starts, np.arange(len(c)), side="right") - 1
    msum = np.zeros(nd); mcnt = np.zeros(nd)
    for (t, sgn, px, qty, taker, fee) in sim.trades:
        k = day_of[min(t, len(c) - 1)]; end = starts[k + 1] - 1
        msum[k] += sgn * (c[min(t + 5, end)] - px) / px * 1e4; mcnt[k] += 1
    ends = starts[1:] - 1; eq = np.r_[0.0, sim.eq[ends]]; eq[-1] = sim.final_pnl
    return sym, np.diff(eq), msum, mcnt
if __name__ == "__main__":
    with Pool() as p: R = p.map(run, SYMS)
    dates = [str(DATA["AAPL"]["d"][i]) for i in phases(DATA["AAPL"]["d"])[2][:-1]]; IS = np.array([d < SPLIT for d in dates]); nd = len(dates)
    P = np.array([r[1] for r in R]); MS = np.array([r[2] for r in R]); MC = np.array([r[3] for r in R])
    res = {}
    print(f"all names: IS {P[:, IS].sum():.0f} OOS {P[:, ~IS].sum():.0f}")
    for L in (20, 40, 60):
        for thr in (0.0, -0.25, -0.5):
            act = np.zeros_like(P, bool)
            for k in range(L, nd):
                m = MS[:, k - L:k].sum(1) / np.maximum(MC[:, k - L:k].sum(1), 1); act[:, k] = m > thr
            d = (P * act).sum(0); mi = IS & (np.arange(nd) >= L)
            sh = d[~IS].mean() / d[~IS].std() * np.sqrt(252) if d[~IS].std() else 0
            res[f"L{L}_t{thr}"] = dict(is_=float(d[mi].sum()), oos=float(d[~IS].sum()), names=float(act[:, ~IS].sum(0).mean()), sharpe=float(sh), pos_days=float((d[~IS] > 0).mean()))
            print(f"walk-forward markout, {L} sessions, > {thr:5.2f} bp: IS {d[mi].sum():7.0f}  OOS {d[~IS].sum():7.0f}  avg names {act[:, ~IS].sum(0).mean():4.1f}  OOS Sharpe {sh:5.2f}  win days {(d[~IS] > 0).mean():.0%}")
    # combination with the replay-P&L rule (autopilot today)
    for L in (60,):
        actp = np.zeros_like(P, bool); actm = np.zeros_like(P, bool)
        for k in range(L, nd):
            actp[:, k] = P[:, k - L:k].sum(1) > 0
            actm[:, k] = MS[:, k - L:k].sum(1) / np.maximum(MC[:, k - L:k].sum(1), 1) > -0.25
        for nm, a in (("replay P&L > 0 (autopilot now)", actp), ("markout > -0.25 bp", actm), ("both", actp & actm), ("either", actp | actm)):
            d = (P * a).sum(0); print(f"  L60 {nm:32s} OOS {d[~IS].sum():7.0f}  names {a[:, ~IS].sum(0).mean():4.1f}")
            res[f"cmp_{nm}"] = float(d[~IS].sum())
    json.dump(res, open("markout_wf.json", "w"))
