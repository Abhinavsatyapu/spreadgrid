"""Video's test applied to our grid: is E[edge per fill] > 0?  Markout = price move after the fill in our favour,
per share, in basis points of price: buy -> (p[t+h]-px)/px, sell -> (px-p[t+h])/px.  Edge at fill = vs that minute's close."""
import numpy as np, json
from multiprocessing import Pool
from mmbt import Cfg, Sim
from stocks_real import DATA, phases
from ablation import FINAL
SYMS = sorted(DATA); SPLIT = "2023-08-01"; H = [0, 1, 5, 30]
def run(sym):
    x = DATA[sym]; ph, ds, starts = phases(x["d"]); c = x["c"].astype(float)
    sim = Sim(Cfg(**FINAL), c, ph, x["h"].astype(float), x["l"].astype(float), ds); sim.trades = []; sim.run()
    days = [str(x["d"][i]) for i in starts[:-1]]; day_of = np.searchsorted(starts, np.arange(len(c)), side="right") - 1
    out = {"IS": {h: [] for h in H}, "OOS": {h: [] for h in H}, "n": {"IS": 0, "OOS": 0}, "maker": {"IS": {h: [] for h in H}, "OOS": {h: [] for h in H}}}
    for (t, sgn, px, qty, taker, fee) in sim.trades:
        k = day_of[min(t, len(c) - 1)]; end = starts[k + 1] - 1; part = "IS" if days[k] < SPLIT else "OOS"
        out["n"][part] += 1
        for h in H:
            p2 = c[min(t + h, end)]; bp = sgn * (p2 - px) / px * 1e4
            out[part][h].append(bp)
            if not taker: out["maker"][part][h].append(bp)
    return sym, {p: {h: float(np.mean(v)) if v else 0 for h, v in out[p].items()} for p in ("IS", "OOS")}, \
           {p: {h: float(np.mean(v)) if v else 0 for h, v in out["maker"][p].items()} for p in ("IS", "OOS")}, out["n"]
if __name__ == "__main__":
    with Pool() as p: R = p.map(run, SYMS)
    print("markout bp per fill (all fills) | limit-order fills only      h = 0 / 1 / 5 / 30 min")
    agg = {"IS": {h: [] for h in H}, "OOS": {h: [] for h in H}}
    for s, a, m, n in R:
        print(f"{s:5s} IS " + " ".join(f"{a['IS'][h]:6.2f}" for h in H) + " | OOS " + " ".join(f"{a['OOS'][h]:6.2f}" for h in H) +
              "  || maker OOS " + " ".join(f"{m['OOS'][h]:6.2f}" for h in H) + f"  fills {n['IS']}/{n['OOS']}")
    ism = {s: a["IS"][5] for s, a, m, n in R}; oos = {s: a["OOS"][5] for s, a, m, n in R}
    r = np.corrcoef(np.argsort(np.argsort([ism[s] for s in SYMS])), np.argsort(np.argsort([oos[s] for s in SYMS])))[0, 1]
    print("rank corr IS vs OOS 5-min markout by stock:", round(r, 2))
    json.dump({s: dict(all=a, maker=m, n=n) for s, a, m, n in R}, open("markouts.json", "w"))
