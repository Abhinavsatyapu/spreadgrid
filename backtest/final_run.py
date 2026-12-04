"""
FINAL RUN — the complete system exactly as deployed, walk-forward, 18 US stocks, Feb–Dec 2023.

  Engine:    FINAL rulebook (vol-scaled spacing, inventory skew, trend size tilt + gate, cap 5 / 3 in trend,
             toxic-flow pause, volatility pause, 1.5x wider first 30 min, unwind/stop, reduce-only last 20 min,
             flat 5 min before the close). $2,000 per order.
  Selection: every morning, each name's trailing 60-session average 5-minute markout (edge per fill) from the
             grid's own fills; trade only names above -0.25 bp, best first, up to MAX names.
  Not used (tested, rejected): options overlays, core inventory, intraday trend-off, pre-open chop forecasts.
  Not testable here: earnings filter (no calendar in the data), GEX filter (no open-interest history).

Reported for the out-of-sample half (Aug–Dec) and, for completeness, the in-sample half after the 60-session warm-up.
Stress: fill quality (touch / 1 cent through [base] / 2 cents through) and fees x3.
"""
import json, math, numpy as np
from multiprocessing import Pool
from mmbt import Cfg, Sim
from stocks_real import DATA, phases
from ablation import FINAL

SYMS = sorted(DATA); SPLIT = "2023-08-01"; L = 60; THR = -0.25

def run(args):
    sym, kw = args
    x = DATA[sym]; ph, ds, starts = phases(x["d"]); c = x["c"].astype(float)
    sim = Sim(Cfg(**kw), c, ph, x["h"].astype(float), x["l"].astype(float), ds); sim.trades = []; sim.run()
    nd = len(starts) - 1; day_of = np.searchsorted(starts, np.arange(len(c)), side="right") - 1
    msum = np.zeros(nd); mcnt = np.zeros(nd); taker = np.zeros(nd); fills = np.zeros(nd)
    for (t, sgn, px, qty, tk, fee) in sim.trades:
        k = day_of[min(t, len(c) - 1)]; end = starts[k + 1] - 1
        msum[k] += sgn * (c[min(t + 5, end)] - px) / px * 1e4; mcnt[k] += 1; fills[k] += 1; taker[k] += tk
    ends = starts[1:] - 1; eq = np.r_[0.0, sim.eq[ends]]; eq[-1] = sim.final_pnl
    return sym, np.diff(eq), msum, mcnt, fills, taker

def system(R, maxn):
    P = np.array([r[1] for r in R]); MS = np.array([r[2] for r in R]); MC = np.array([r[3] for r in R])
    nd = P.shape[1]; act = np.zeros_like(P, bool)
    for k in range(L, nd):
        m = MS[:, k - L:k].sum(1) / np.maximum(MC[:, k - L:k].sum(1), 1)
        ok = np.nonzero((m > THR) & (MC[:, k - L:k].sum(1) >= 30))[0]
        ok = ok[np.argsort(-m[ok])][:maxn]; act[ok, k] = True
    return P, act

def stats(d, active_names=None):
    eq = np.cumsum(d); dd = float((eq - np.maximum.accumulate(eq)).min())
    sd = d.std(ddof=1) if len(d) > 1 else 0
    return dict(total=float(d.sum()), days=int(len(d)), avg=float(d.mean()), sharpe=float(d.mean() / sd * math.sqrt(252)) if sd else 0.0,
                win=float((d > 0).mean()), worst=float(d.min()), best=float(d.max()), maxdd=dd,
                names=float(active_names) if active_names is not None else None)

if __name__ == "__main__":
    dates = [str(DATA["AAPL"]["d"][i]) for i in phases(DATA["AAPL"]["d"])[2][:-1]]
    IS = np.array([d < SPLIT for d in dates]); nd = len(dates); warm = np.arange(nd) >= L
    variants = {"base (1 cent through)": FINAL, "touch fills": dict(FINAL, fill_through=0.0),
                "2 cents through": dict(FINAL, fill_through=0.02), "fees x3": dict(FINAL, maker_fee=0.00009, taker_fee=0.00009)}
    out = {"dates": dates, "split": SPLIT, "lookback": L, "threshold_bp": THR, "runs": {}}
    with Pool() as p:
        for vname, kw in variants.items():
            R = p.map(run, [(s, kw) for s in SYMS], chunksize=1)
            P = np.array([r[1] for r in R])
            allon = P.sum(0)
            rows = {"all 18 names, every day": (allon, None, np.ones_like(P, bool))}
            for maxn in ([4, 6, 8, 18] if vname.startswith("base") else [4, 6]):
                _, act = system(R, maxn); rows[f"system, up to {maxn} names" if maxn < 18 else "system, no cap"] = ((P * act).sum(0), act[:, ~IS].sum(0).mean(), act)
            out["runs"][vname] = {}
            for rname, (d, nm, act) in rows.items():
                o = stats(d[~IS], nm); i = stats(d[IS & warm], act[:, IS & warm].sum(0).mean() if nm is not None else None)
                per = {s: float((P[j] * act[j])[~IS].sum()) for j, s in enumerate(SYMS)}
                days_on = {s: int(act[j, ~IS].sum()) for j, s in enumerate(SYMS)}
                out["runs"][vname][rname] = dict(oos=o, is_=i, per=per, days_on=days_on, daily_oos=d[~IS].round(2).tolist())
                print(f"{vname:22s} {rname:26s} OOS {o['total']:7.0f}  Sharpe {o['sharpe']:5.2f}  win {o['win']:.0%}  maxDD {o['maxdd']:7.0f}  worst {o['worst']:6.0f}"
                      f"  names {o['names'] if o['names'] is not None else 18:4.1f} | IS(after warm-up) {i['total']:7.0f} Sharpe {i['sharpe']:5.2f}", flush=True)
            if vname.startswith("base"):
                f = np.array([r[4] for r in R]); tk = np.array([r[5] for r in R])
                out["fills_per_day"] = float(f[:, ~IS].sum() / (~IS).sum()); out["market_share"] = float(tk[:, ~IS].sum() / max(1, f[:, ~IS].sum()))
    json.dump(out, open("final_run.json", "w"))
