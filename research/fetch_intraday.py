"""Download intraday + daily bars with yfinance and save them as CSVs in data/.

Runs on GitHub Actions (or your machine). Regular trading hours only, split/dividend adjusted.
yfinance limits: 1m=7d, 5m/15m/30m=60d, 60m=730d.
"""
import sys
from pathlib import Path

import pandas as pd
import yfinance as yf

SYMS = sys.argv[1].split(",") if len(sys.argv) > 1 else ["QQQ", "MU", "AMD", "SNDK", "IEF"]
PLAN = {"5m": "60d", "15m": "60d", "60m": "730d", "1d": "max"}
out = Path("data")
out.mkdir(exist_ok=True)
for iv, period in PLAN.items():
    for s in SYMS:
        df = yf.Ticker(s).history(period=period, interval=iv, auto_adjust=True, prepost=False)
        if df.empty:
            print(f"!! no data {s} {iv}")
            continue
        idx = df.index.tz_convert("America/New_York").tz_localize(None) if df.index.tz is not None else df.index
        o = pd.DataFrame({"timestamp": idx, "open": df.Open.values, "high": df.High.values, "low": df.Low.values,
                          "close": df.Close.values, "volume": df.Volume.values})
        o.to_csv(out / f"{s}_{iv}.csv", index=False)
        print(f"{s} {iv}: {len(o)} bars {o.timestamp.iloc[0]} -> {o.timestamp.iloc[-1]}")
