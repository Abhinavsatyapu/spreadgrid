"""Hyperliquid candles WITH trade counts (`n`) for every mapped perp, QQQ (xyz:XYZ100) and the bond
proxy (xyz:TLT). Hyperliquid has no public historical trade-tape API (`recentTrades` returns the
last 10 trades; the S3 node archive is requester-pays and needs AWS credentials), so historical tick
bars are rebuilt from candle trade counts: a 100-trade bar closes on the first candle where the
cumulative XYZ100 trade count crosses the next multiple of 100 (see spreadgrid/tickbars.py).
Candle limits: 5,000 per request -> 1m ~3.5 days, 5m ~17 days, 15m ~52 days.

Prices are converted to stock-equivalent units (QQQ share, stock share) with factors from the
last common yfinance bar, the same calibration the live engine applies.

    python research/fetch_tick_proxy.py      -> data/ticks/candles_{1m,5m,15m}.csv.gz, data/ticks/factors.json
"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from spreadgrid.feeds.hyperliquid import hl_post  # noqa: E402

U = json.load(open(ROOT / "config/perp_universe.json"))
MAP = {t: c for t, c in U["map"].items() if t not in U.get("watch_only", [])}
STEP = {"1m": 60_000, "5m": 300_000, "15m": 900_000}


def candles(coin: str, iv: str, end: int):
    for a in range(3):
        try:
            return hl_post({"type": "candleSnapshot", "req": {"coin": coin, "interval": iv,
                                                                "startTime": end - 5000 * STEP[iv], "endTime": end}}, 30)
        except Exception:
            time.sleep(1 + a)
    return []


def main():
    end = int(time.time() * 1000)
    out = ROOT / "data/ticks"
    out.mkdir(parents=True, exist_ok=True)
    yf = pd.read_csv(ROOT / "data/intraday/close_5m.csv.gz", index_col=0, parse_dates=True)
    ref_ts = yf.index[-1]
    factors = {}
    for iv in ("1m", "5m", "15m"):
        with ThreadPoolExecutor(6) as ex:
            res = dict(zip(MAP, ex.map(lambda c: candles(c, iv, end), MAP.values())))
        cols, nq = {}, None
        for t, cs in res.items():
            if not cs:
                continue
            idx = pd.to_datetime([c["T"] for c in cs], unit="ms", utc=True).floor("s")
            cols[t] = pd.Series([float(c["c"]) for c in cs], index=idx)
            if t == "QQQ":
                nq = pd.Series([int(c["n"]) for c in cs], index=idx)
            cols[t + "__n"] = pd.Series([int(c["n"]) for c in cs], index=idx)
        df = pd.DataFrame(cols).sort_index()
        df = df[~df.index.duplicated()]
        if iv == "5m":                                   # calibration at the last common yfinance bar
            for t in MAP:
                if t in df and t in yf and yf[t].iloc[-1] == yf[t].iloc[-1]:
                    near = df[t].dropna()
                    near = near[near.index <= ref_ts + pd.Timedelta(minutes=5)]
                    if len(near):
                        factors[t] = float(yf[t].iloc[-1] / near.iloc[-1])
        df.to_csv(out / f"candles_{iv}.csv.gz")
        print(iv, df.shape, df.index[0], df.index[-1], "QQQ trades", int(nq.sum()) if nq is not None else 0, file=sys.stderr)
    json.dump({"ref_ts": str(ref_ts), "factors": factors}, open(out / "factors.json", "w"), indent=1)


if __name__ == "__main__":
    main()
