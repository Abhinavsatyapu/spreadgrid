"""Intra-industry pairs vs stock-vs-index, daily bars, through the real Engine.

Each pair: mean-reversion grid and momentum, vol-sized levels (2% annual vol per level),
no-trade band 10%, 3 bp slippage + IBKR commission + borrow. Scored with a 60/40
in-sample / out-of-sample split.   python research/pairs_study.py
"""
import json
import logging
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
logging.disable(logging.CRITICAL)
from spreadgrid.backtest import run_backtest      # noqa: E402
from spreadgrid.config import load_config         # noqa: E402

PAIRS = [("MU", "QQQ"), ("MU", "SMH"), ("MU", "WDC"), ("STX", "WDC"), ("AMD", "NVDA"), ("AMD", "SMH"),
         ("AVGO", "MRVL"), ("AMAT", "LRCX"), ("KLAC", "LRCX"), ("TXN", "ADI"), ("MCHP", "ADI"),
         ("NXPI", "ON"), ("QCOM", "AVGO"), ("CDNS", "SNPS"), ("MSFT", "GOOGL")]
MODES = {"MR": {"mode": "mean_reversion", "lookback": 60, "entry_z": [2.0, 2.5], "exit_z": 0.0,
                "stop_z": 3.0, "max_half_life": 15, "regime_rule": "none", "risk_per_level": 0.02},
         "MOM": {"mode": "momentum", "lookback": 120, "entry_z": [1.0], "exit_z": 0.5,
                 "regime_rule": "none", "risk_per_level": 0.02}}


def seg(eq, cap=100_000):
    r = eq.diff().dropna() / cap
    return (r.mean() / r.std() * math.sqrt(252) if r.std() > 0 else 0.0,
            r.mean() * 252, ((eq - eq.cummax()) / cap).min())


def main():
    px = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True).loc["2003":]
    rows = []
    for t, h in PAIRS:
        d = px[[t, h, "IEF"]].dropna(subset=[t, h])
        if len(d) < 800:
            continue
        cut = d.index[int(len(d) * 0.6)]
        for mname, sp in MODES.items():
            cfg = load_config(target=t, hedge=h, bond="", strategy="spread_grid", spread=sp,
                              data={"interval": "1d"}, costs={"bars_per_year": 252, "slippage_bps": 3.0},
                              execution={"rebalance_band_pct": 0.10},
                              risk={"max_drawdown_pct": 1.0, "max_daily_loss_pct": 0.99,
                                    "max_orders_per_min": 10**6, "max_symbol_notional": 10**7,
                                    "max_order_notional": 10**7, "max_gross_leverage": 10})
            r = run_backtest(cfg, d)
            eq = r["history"]["equity"]
            a, b = seg(eq.loc[:cut]), seg(eq.loc[cut:])
            rows.append({"pair": f"{t}/{h}", "mode": mname, "is_sharpe": a[0], "oos_sharpe": b[0],
                         "oos_ann": b[1], "oos_dd": b[2], "full_sharpe": seg(eq)[0],
                         "in_mkt": float((r["history"]["gross"] > 0).mean()), "fills": r["stats"]["fills"],
                         "start": str(d.index[0].date()), "cut": str(cut.date())})
            print(rows[-1]["pair"], mname, round(a[0], 2), round(b[0], 2), flush=True)
    R = pd.DataFrame(rows)
    R["passes"] = (R.is_sharpe >= 0) & (R.oos_sharpe >= 0.3) & (R.oos_dd > -0.10)
    Path(ROOT / "results").mkdir(exist_ok=True)
    R.to_csv(ROOT / "results/pairs_study.csv", index=False)
    print(R.round(2).to_string(index=False))


if __name__ == "__main__":
    main()
