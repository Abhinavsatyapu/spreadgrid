"""Intraday walk-forward study: every ticker x interval x rule set, through the real Engine.

Honest selection: for each ticker/interval the rule set is chosen on the IN-SAMPLE
60% only; the reported number is what that choice did on the unseen last 40%.

    python research/intraday_study.py            # reads data/<SYM>_<interval>.csv
Outputs results/intraday_study.csv (every run) and results/intraday_study.json (summary).
"""
from __future__ import annotations

import itertools
import json
import logging
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
logging.disable(logging.CRITICAL)

from spreadgrid.backtest import run_backtest          # noqa: E402
from spreadgrid.config import load_config             # noqa: E402
from spreadgrid.feeds.base import INTERVAL_BARS_PER_YEAR  # noqa: E402
from spreadgrid.feeds.providers import CSVProvider    # noqa: E402

TICKERS = [t for t in (sys.argv[1].split(",") if len(sys.argv) > 1 else
                       ["MU", "AMD", "SNDK", "NVDA", "AVGO", "TSM"])]
INTERVALS = ["5m", "15m", "60m"]
SPLIT = 0.6
CAP = 100_000


def rule_sets():
    for L, ent, ex, hl in itertools.product([26, 78], [(1.5, 2.0, 2.5), (2.0, 2.5)], [0.0, 0.5], [99.0, 10.0]):
        yield f"MR L{L} z{ent[0]}x{len(ent)} ex{ex} hl{hl:g}", {
            "mode": "mean_reversion", "lookback": L, "entry_z": list(ent), "exit_z": ex,
            "stop_z": 3.0, "max_half_life": hl, "regime_rule": "none", "cooldown_bars": 6}
    for L, ent in itertools.product([26, 78], [1.0, 1.5]):
        yield f"MOM L{L} z{ent}", {"mode": "momentum", "lookback": L, "entry_z": [ent], "exit_z": 0.5,
                                    "regime_rule": "none"}


def seg_stats(eq: pd.Series, bpy: int) -> dict:
    r = eq.diff().dropna() / CAP
    if len(r) < 20 or r.std() == 0:
        return {"sharpe": 0.0, "ann": 0.0, "dd": 0.0, "trades_days": 0}
    days = len(set(eq.index.date))
    daily = (eq.groupby(eq.index.date).last().diff().dropna()) / CAP
    sh = daily.mean() / daily.std() * math.sqrt(252) if len(daily) > 5 and daily.std() > 0 else 0.0
    return {"sharpe": float(sh), "ann": float(daily.mean() * 252), "dd": float(((eq - eq.cummax()) / CAP).min()),
            "days": days, "hit_days": float((daily > 0).mean()) if len(daily) else 0.0}


def main():
    prov = CSVProvider("data")
    rows = []
    t0 = time.time()
    for iv in INTERVALS:
        try:
            px_all = prov.history_many(["QQQ", "IEF", *TICKERS], iv, 10**7)
        except Exception as e:
            print("skip", iv, e)
            continue
        bpy = INTERVAL_BARS_PER_YEAR[iv]
        for t in TICKERS:
            if t not in px_all or px_all[t].notna().sum() < 300:
                continue
            px = px_all[["QQQ", "IEF", t]].dropna(subset=["QQQ", t])
            cut = px.index[int(len(px) * SPLIT)]
            for name, sp in rule_sets():
                cfg = load_config(target=t, strategy="spread_grid", spread=sp,
                                  data={"interval": iv}, costs={"bars_per_year": bpy, "slippage_bps": 3.0},
                                  risk={"max_drawdown_pct": 1.0, "max_daily_loss_pct": 0.99,
                                        "max_orders_per_min": 10**6})
                h = run_backtest(cfg, px)["history"]
                eq = h["equity"]
                ins, oos = seg_stats(eq.loc[:cut], bpy), seg_stats(eq.loc[cut:], bpy)
                rows.append({"interval": iv, "ticker": t, "rules": name, **{f"is_{k}": v for k, v in ins.items()},
                             **{f"oos_{k}": v for k, v in oos.items()},
                             "in_mkt": float((h["gross"] > 0).mean()), "bars": len(h),
                             "start": str(px.index[0]), "cut": str(cut), "end": str(px.index[-1])})
            print(f"{iv} {t} done ({time.time() - t0:.0f}s)", flush=True)
    R = pd.DataFrame(rows)
    Path("results").mkdir(exist_ok=True)
    R.to_csv("results/intraday_study.csv", index=False)
    summary = []
    for (iv, t), g in R.groupby(["interval", "ticker"]):
        best = g.sort_values("is_sharpe", ascending=False).iloc[0]     # chosen on in-sample only
        summary.append({"interval": iv, "ticker": t, "chosen_rules": best["rules"],
                        "is_sharpe": best["is_sharpe"], "oos_sharpe": best["oos_sharpe"],
                        "oos_ann": best["oos_ann"], "oos_dd": best["oos_dd"], "oos_days": best.get("oos_days", 0),
                        "median_oos_sharpe_all_rules": float(g["oos_sharpe"].median()),
                        "share_rules_oos_positive": float((g["oos_sharpe"] > 0).mean()),
                        "mr_median_oos": float(g[g.rules.str.startswith("MR")]["oos_sharpe"].median()),
                        "mom_median_oos": float(g[g.rules.str.startswith("MOM")]["oos_sharpe"].median()),
                        # robustness: the chosen rules must pass AND most neighbouring rule sets must
                        # also be positive out-of-sample, else a lucky parameter pick is rejected
                        "passes_gate": bool(best["is_sharpe"] >= 0 and best["oos_sharpe"] >= 0.3
                                            and best["oos_dd"] > -0.10
                                            and (g["oos_sharpe"] > 0).mean() >= 0.5)})
    json.dump(summary, open("results/intraday_study.json", "w"), indent=1, default=float)
    print(pd.DataFrame(summary).round(2).to_string(index=False))


if __name__ == "__main__":
    main()
