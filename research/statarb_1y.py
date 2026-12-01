"""Last-12-months OOS slice (2025-12-01 .. 2026-11-27) for Live vs A (z stop 5 + time stop 6x half-life) vs
B (ML meta-label gate p >= 0.5), on core17 and core+scan. Same costs/setup as research/statarb_winrate.py
(simulated over the full OOS period from 2024-07, stats on bars and trades entered in the window).
    -> results/statarb_1y.json"""
from __future__ import annotations

import json
import multiprocessing as mp
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import statarb_v2 as M  # noqa: E402
import statarb_winrate as W  # noqa: E402
from spreadgrid import statarb2 as S  # noqa: E402

VARS = {"Live": dict(W.BASE), "A: z stop 5 + 6x HL": dict(W.BASE, z_stop=5.0, tk=6), "B: ML p>=0.5": dict(W.BASE, ml=0.5)}


def main():
    M.D = D = M.Data()
    Us = {"core17": W.build_core(), "core+scan": W.build_core_scan()}
    with mp.get_context("fork").Pool(7) as pool:
        for nm, (U, keys) in Us.items():
            for tk in (3, 6):
                U[f"tm{tk}"] = np.ascontiguousarray(S.tmax_from_hl(U["hl"], tk, 70))
            W.add_features(U, keys, pool)
        P, _, _ = W.ml_gate(*Us["core+scan"], pool)
    Us["core+scan"][0]["P"] = P
    kk = {k: j for j, k in enumerate(Us["core+scan"][1])}
    Us["core17"][0]["P"] = np.column_stack([P[:, kk[k]] for k in Us["core17"][1]])
    a = int(np.searchsorted(D.idx, pd.Timestamp("2025-12-01", tz="UTC")))
    out = {"window": [str(D.idx[a]), str(D.idx[-1])], "universes": {}}
    for nm, (U, keys) in Us.items():
        res = {}
        for v, c in VARS.items():
            p, T = W.run(U, c, D.oos0)
            st = W.tstats(p, T, a, D.n); st.pop("_d"); st.pop("_sr")
            ny = D.idx[a:].tz_convert("America/New_York")
            st["monthly"] = {str(k): round(float(x), 2) for k, x in pd.Series(p[a:], index=ny).groupby(ny.strftime("%Y-%m")).sum().items()}
            res[v] = st
            print(nm, v, {k: st[k] for k in ("trades", "win_pct", "net", "max_dd", "pf", "sharpe")})
        out["universes"][nm] = res
        print(nm, "Live monthly", res["Live"]["monthly"])
    json.dump(M._clean(out), open(ROOT / "results/statarb_1y.json", "w"), indent=1)


if __name__ == "__main__":
    main()
