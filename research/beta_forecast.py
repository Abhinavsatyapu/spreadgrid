"""How accurate are beta forecasts? Predicted vs realized move ratio (ticker % move / QQQ % move).

At non-overlapping points t, betas use only data up to t. Over the next h bars:
  realized ratio = ticker return / QQQ return (only when |QQQ return| >= a threshold, else the ratio
  is noise), predicted ratio = upside beta if QQQ rose, downside beta if it fell ("asymmetric"),
  the plain beta ("symmetric"), or 1 (naive).
Also: does picking the pair by expected $ capture at 1:1 shares ((beta*P - Q) per 1% QQQ move) pick
the ticker that actually captured the most?

    python research/beta_forecast.py  -> results/beta_forecast.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))
from grid_search import PAIRS, Panel  # noqa: E402
from spreadgrid.beta_capture import capture_betas  # noqa: E402

SETS = {"1000T_long": (10, 0.0025), "5m": (12, 0.0025), "60m": (7, 0.005), "daily": (5, 0.01)}


def evaluate(name):
    D = Panel(name)
    h, thr = SETS[name]
    cols = [c for c in PAIRS if c in D.cols]
    S = D.S[cols].ffill()
    b = capture_betas(S, D.q, D.beta_win[0])
    P, Q = S.to_numpy(float), D.Q
    oos = int(np.searchsorted(D.idx, D.oos_start))
    rows, picks = [], []
    for t in range(max(oos, D.beta_win[0]), D.n - h, h):
        rq = Q[t + h] / Q[t] - 1
        rs = P[t + h] / P[t] - 1
        bu, bd, bb, cr = (b[k].iloc[t].to_numpy() for k in ("beta_up", "beta_dn", "beta", "corr"))
        up = rq > 0
        pred_a = np.where(up, bu, bd)
        for j, c in enumerate(cols):
            if not (np.isfinite(rs[j]) and np.isfinite(pred_a[j]) and np.isfinite(bb[j])):
                continue
            rows.append((t, c, rq, rs[j], pred_a[j], bb[j], P[t, j], Q[t]))
        if abs(rq) >= thr:
            # pair choice for a level opened now: expected $ capture per 1% QQQ move, side by direction
            exp = np.where(up, bu * P[t] - Q[t], bd * P[t] - Q[t]) * 0.01
            real = np.sign(rq) * (P[t + h] - P[t]) - np.sign(rq) * (Q[t + h] - Q[t])   # realized pair P&L
            ok = np.isfinite(exp) & np.isfinite(real)
            if ok.sum() >= 3:
                e, r = np.where(ok, exp, -1e18), np.where(ok, real, np.nan)
                jbest = int(np.argmax(e))
                picks.append({"pick_real": float(r[jbest]), "mean_real": float(np.nanmean(r)),
                              "best_real": float(np.nanmax(r)), "hit": bool(r[jbest] == np.nanmax(r)), "n": int(ok.sum()),
                              "rank_corr": float(pd.Series(e[ok]).corr(pd.Series(r[ok]), method="spearman"))})
    df = pd.DataFrame(rows, columns=["t", "ticker", "rq", "rs", "pred_asym", "pred_sym", "p", "q"])
    big = df[df["rq"].abs() >= thr].copy()
    big["real_ratio"] = big["rs"] / big["rq"]
    out = {"horizon_bars": h, "qqq_move_threshold": thr, "observations": int(len(big)), "points": int(df["t"].nunique())}
    for nm, col in (("asymmetric (up/down beta)", "pred_asym"), ("symmetric beta", "pred_sym"), ("naive ratio = 1", None)):
        pred = big[col] if col else pd.Series(1.0, index=big.index)
        err = (big["real_ratio"] - pred).abs()
        mv_pred = pred * big["rq"]
        slope = float(np.polyfit(mv_pred, big["rs"], 1)[0]) if len(big) > 10 else float("nan")
        r2 = float(1 - ((big["rs"] - mv_pred) ** 2).sum() / ((big["rs"] - big["rs"].mean()) ** 2).sum())
        # 1:1 shares: does the ticker move more DOLLARS than QQQ (predicted vs realized)?
        pd_ = pred * big["p"] > big["q"]
        rd = big["rs"] * big["p"] / (big["rq"] * big["q"]) > 1
        out[nm] = {"median_abs_ratio_error": float(err.median()), "r2_of_ticker_move": r2,
                   "calibration_slope": slope, "dollar_beta_gt1_hit_rate": float((pd_ == rd).mean()),
                   "corr_pred_vs_real_ratio": float(pred.corr(big["real_ratio"].clip(-10, 10))) if col else None}
    by = big.groupby("ticker").apply(lambda g: pd.Series({
        "n": len(g), "pred_ratio_median": g["pred_asym"].median(), "real_ratio_median": g["real_ratio"].median(),
        "median_abs_error": (g["real_ratio"] - g["pred_asym"]).abs().median()}), include_groups=False)
    out["by_ticker"] = json.loads(by.round(3).to_json(orient="index"))
    if picks:
        pk = pd.DataFrame(picks)
        out["pair_choice"] = {"decisions": len(pk), "top_pick_was_best_rate": float(pk["hit"].mean()),
                              "random_rate": float((1 / pk["n"]).mean()),
                              "avg_pair_pnl_of_pick": float(pk["pick_real"].mean()),
                              "avg_pair_pnl_all_pairs": float(pk["mean_real"].mean()),
                              "avg_spearman_rank_corr": float(pk["rank_corr"].mean())}
    return out


if __name__ == "__main__":
    res = {n: evaluate(n) for n in (sys.argv[1:] or SETS)}
    json.dump(res, open(ROOT / "results/beta_forecast.json", "w"), indent=1, default=str)
    for n, r in res.items():
        a, s0, nv = r["asymmetric (up/down beta)"], r["symmetric beta"], r["naive ratio = 1"]
        print(n, r["observations"], "obs | asym err", round(a["median_abs_ratio_error"], 2), "R2", round(a["r2_of_ticker_move"], 3),
              "slope", round(a["calibration_slope"], 2), "$hit", round(a["dollar_beta_gt1_hit_rate"], 2),
              "| sym err", round(s0["median_abs_ratio_error"], 2), "R2", round(s0["r2_of_ticker_move"], 3),
              "| naive err", round(nv["median_abs_ratio_error"], 2), "R2", round(nv["r2_of_ticker_move"], 3),
              "| choice", {k: round(v, 3) for k, v in r.get("pair_choice", {}).items()})
