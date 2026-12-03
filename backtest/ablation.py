import json
from multiprocessing import Pool
from rules_exp import evaluate, line, H
FINAL = dict(H, trend_skew=0.5, trend_size=1.0, trend_widen=0.0, tox_n=2, tox_win=5, tox_cool=10, vol_k=4.0, vol_cool=5, open_mult=1.5, open_min=30)
NOVOL = dict(FINAL, vol_k=0.0)
V = {
 "FINAL (greedy)": FINAL,
 "FINAL - vol pause": NOVOL,
 "FINAL - vol pause - price shift (size tilt only)": dict(NOVOL, trend_skew=0.0),
 "FINAL - vol pause + defend": dict(NOVOL, defend=True),
 "FINAL - vol pause - price shift + defend": dict(NOVOL, trend_skew=0.0, defend=True),
}
if __name__ == "__main__":
    out = {}
    with Pool() as p:
        for n, kw in V.items():
            e = evaluate(p, kw); out[n] = dict(kw=kw, **e); print(line(n, e), flush=True)
    json.dump(out, open("ablation.json", "w"))
