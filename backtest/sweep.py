import itertools, json, sys
import numpy as np
from multiprocessing import Pool
from mmbt import Cfg, Sim, metrics, scenarios

SEEDS = int(sys.argv[1]) if len(sys.argv) > 1 else 8
GRID = []
for qmax, skew, tf in itertools.product([5, 10, 20], [0, 1, 2, 3], [None, 1.0, 2.0, 4.0]):
    GRID.append(dict(mode="skew", q_max=qmax, skew=skew, trend_filter=tf is not None, trend_k=tf or 0))

def job(seed):
    rng = np.random.default_rng(1000+seed)
    sc = scenarios(rng)
    out = []
    for name, path in sc.items():
        out.append((name, "current", metrics(Sim(Cfg(mode="current"), path).run())))
        for i, kw in enumerate(GRID):
            out.append((name, i, metrics(Sim(Cfg(**kw), path).run())))
    return out

if __name__ == "__main__":
    with Pool() as pool:
        rows = [r for part in pool.map(job, range(SEEDS)) for r in part]
    json.dump(dict(grid=GRID, rows=rows), open("sweep.json", "w"))
    # summarise: mean pnl over all scenarios, worst scenario mean, mean max_inv
    import collections
    by = collections.defaultdict(lambda: collections.defaultdict(list))
    for sc, k, m in rows: by[k][sc].append(m)
    def summ(k):
        scm = {sc: np.mean([m["pnl"] for m in v]) for sc, v in by[k].items()}
        dd = np.mean([m["maxdd"] for v in by[k].values() for m in v])
        mi = np.mean([m["max_inv"] for v in by[k].values() for m in v])
        sd = np.std([m["pnl"] for v in by[k].values() for m in v])
        return np.mean(list(scm.values())), min(scm.values()), dd, mi, sd, scm
    res = []
    for k in ["current"] + list(range(len(GRID))):
        a, w, dd, mi, sd, scm = summ(k)
        res.append((k, a, w, dd, mi, sd, scm))
    res.sort(key=lambda r: -r[1])
    print(f"{'cfg':55s} {'avgPnL':>7s} {'worstSc':>8s} {'avgDD':>7s} {'maxInv':>6s} {'sd':>6s}")
    for k, a, w, dd, mi, sd, scm in res[:25] + [r for r in res if r[0] == "current"]:
        label = "CURRENT" if k == "current" else str({x: GRID[k][x] for x in ("q_max", "skew", "trend_k")})
        print(f"{label:55s} {a:7.1f} {w:8.1f} {dd:7.1f} {mi:6.1f} {sd:6.1f}")
