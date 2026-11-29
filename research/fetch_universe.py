"""Daily history (max) for the stat-arb universe + earnings dates, saved to data/universe/.

Universe = liquid US semiconductors and large-cap tech, plus hedge ETFs.
NOTE: chosen from today's survivors -> survivorship bias; the backtest only uses a
stock once it has 1 year of history, which limits but does not remove that bias.
"""
import time
from pathlib import Path

import pandas as pd
import yfinance as yf

SEMIS = ["NVDA", "AMD", "MU", "INTC", "AVGO", "QCOM", "TXN", "ADI", "MCHP", "NXPI", "ON", "MRVL",
         "LRCX", "AMAT", "KLAC", "TER", "ASML", "TSM", "MPWR", "SWKS", "QRVO", "WDC", "STX", "SNDK",
         "SMCI", "ARM", "GFS", "COHR", "ENTG", "MKSI", "LSCC", "SLAB", "AMKR"]
TECH = ["AAPL", "MSFT", "GOOGL", "META", "AMZN", "ORCL", "CRM", "ADBE", "NFLX", "CSCO", "IBM",
        "DELL", "HPQ", "ANET", "CDNS", "SNPS", "NOW", "INTU"]
ETFS = ["QQQ", "SMH", "SPY", "IEF", "XLK", "SOXX"]
import json as _json
_U = _json.load(open(Path(__file__).resolve().parents[1] / "config/perp_universe.json"))
_PERP = list(_U["map"])
YAHOO = _U.get("yahoo", {})                      # perp ticker -> Yahoo symbol (foreign listings differ)
TECH = TECH + [t for t in _PERP if t not in SEMIS + TECH + ETFS]       # every Hyperliquid equity perp
out = Path("data/universe")
out.mkdir(parents=True, exist_ok=True)

closes, vols = {}, {}
ysym = {s: YAHOO.get(s, s) for s in SEMIS + TECH + ETFS}
df = yf.download(sorted(set(ysym.values())), period="max", interval="1d", auto_adjust=True,
                 group_by="ticker", threads=True, progress=False)
for s in SEMIS + TECH + ETFS:
    try:
        d = df[ysym[s]].dropna(subset=["Close"])
        closes[s], vols[s] = d["Close"], d["Volume"]
        print(s, len(d), d.index[0].date())
    except Exception as e:
        print("!!", s, e)
pd.DataFrame(closes).sort_index().to_csv(out / "close_1d.csv", float_format="%.4f")
pd.DataFrame(vols).sort_index().to_csv(out / "volume_1d.csv", float_format="%.0f")

rows = []
import os
for s in ([] if os.environ.get("SKIP_EARNINGS") else SEMIS + TECH):
    try:
        e = yf.Ticker(ysym[s]).get_earnings_dates(limit=100)
        if e is not None and len(e):
            for ts, r in e.iterrows():
                rows.append({"ticker": s, "date": pd.Timestamp(ts).tz_localize(None).date(),
                             "hour": pd.Timestamp(ts).hour, "eps_est": r.get("EPS Estimate"),
                             "eps_act": r.get("Reported EPS"), "surprise_pct": r.get("Surprise(%)")})
        print("earnings", s, 0 if e is None else len(e))
    except Exception as ex:
        print("!! earnings", s, ex)
    time.sleep(0.5)
if rows:
    pd.DataFrame(rows).to_csv(out / "earnings.csv", index=False)
