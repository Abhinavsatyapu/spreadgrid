import json, math, numpy as np, pickle, os
from multiprocessing import Pool
from regime_rules import job, SYMS, SPLIT
from stocks_real import DATA, phases
from ablation import FINAL
CF = {"FINAL": FINAL, "OFF45_30F": dict(FINAL, trend_off=0.45, trend_off_win=30, trend_off_flat=True), "OFF45_30": dict(FINAL, trend_off=0.45, trend_off_win=30)}
if __name__ == "__main__":
    f = "select_cache.pkl"
    if os.path.exists(f): P = pickle.load(open(f, "rb"))
    else:
        with Pool() as p: res = p.map(job, [(s, kw) for kw in CF.values() for s in SYMS], chunksize=1)
        P = {}; i = 0
        for n in CF:
            for s in SYMS: P[(n, s)] = res[i][0]; i += 1
        pickle.dump(P, open(f, "wb"))
    dates = [str(DATA["AAPL"]["d"][i]) for i in phases(DATA["AAPL"]["d"])[2][:-1]]; IS = np.array([d < SPLIT for d in dates]); nd = len(dates)
    out = {}
    for n in CF:
        D = np.array([P[(n, s)] for s in SYMS])
        allp = D.sum(0)
        pos_is = [i for i, s in enumerate(SYMS) if D[i, IS].sum() > 0]
        line = f"{n:10s} all OOS {allp[~IS].sum():7.0f} | IS-positive names {[SYMS[i] for i in pos_is]} OOS {D[pos_is][:, ~IS].sum():6.0f}"
        # walk-forward: active if trailing L-session P&L > 0 (and at least L sessions of history); re-evaluated daily
        for L in (20, 40, 60):
            act = np.zeros_like(D, bool)
            for k in range(L, nd): act[:, k] = D[:, k - L:k].sum(1) > 0
            sel = (D * act); daily = sel.sum(0); m_is = IS & (np.arange(nd) >= L); m_oos = ~IS
            avg_names = act[:, ~IS].sum(0).mean()
            out[f"{n} wf{L}"] = dict(is_=float(daily[m_is].sum()), oos=float(daily[m_oos].sum()), names=float(avg_names),
                                     oos_sharpe=float(daily[m_oos].mean() / daily[m_oos].std() * math.sqrt(252)) if daily[m_oos].std() else 0,
                                     oos_all=float(allp[m_oos].sum()))
            line += f" | WF{L}: IS {daily[m_is].sum():6.0f} OOS {daily[m_oos].sum():6.0f} (avg {avg_names:4.1f} names)"
        out[f"{n} all"] = dict(oos=float(allp[~IS].sum()), is_=float(allp[IS].sum()))
        print(line)
    json.dump(out, open("select_wf.json", "w"))
