"""Intraday closes for the beta-capture study (yfinance: 60m back ~730 days, 5m back ~60 days).

    python research/fetch_intraday_panel.py      -> data/intraday/close_60m.csv.gz, close_5m.csv.gz
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
U = json.load(open(ROOT / "config/perp_universe.json"))
YH = U.get("yahoo", {})
tickers = sorted(set(t for t in U["map"] if t not in U.get("watch_only", [])) | {"QQQ", "TLT", "IEF"})
ysym = {t: YH.get(t, t) for t in tickers}


def fetch(interval: str, period: str) -> pd.DataFrame:
    df = yf.download(list(ysym.values()), interval=interval, period=period, auto_adjust=True, progress=False,
                     group_by="column", threads=True)
    c = df["Close"] if isinstance(df.columns, pd.MultiIndex) else df[["Close"]]
    inv = {v: k for k, v in ysym.items()}
    c = c.rename(columns=inv)
    c.index = pd.to_datetime(c.index, utc=True)
    return c.dropna(how="all").sort_index()


if __name__ == "__main__":
    for iv, per in (("60m", "730d"), ("5m", "60d")):
        c = fetch(iv, per)
        c.to_csv(ROOT / f"data/intraday/close_{iv}.csv.gz")
        print(iv, c.shape, c.index[0], c.index[-1], "QQQ" in c, "TLT" in c, file=sys.stderr)
