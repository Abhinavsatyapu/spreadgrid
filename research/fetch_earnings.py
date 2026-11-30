"""Earnings dates (yfinance) for the mapped universe -> data/earnings.json {ticker: [YYYY-MM-DD,...]}."""
import json, sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import yfinance as yf
ROOT = Path(__file__).resolve().parents[1]
U = json.load(open(ROOT / "config/perp_universe.json"))
names = [t for t in U["map"] if t not in ("QQQ", "TLT", "IEF", "SPY") and t not in U.get("watch_only", [])]
def get(t):
    try:
        d = yf.Ticker(t).get_earnings_dates(limit=12)
        return t, sorted({str(x.date()) for x in d.index}) if d is not None else []
    except Exception as e:
        return t, []
with ThreadPoolExecutor(4) as ex:
    out = dict(ex.map(get, names))
json.dump(out, open(ROOT / "data/earnings.json", "w"), indent=0)
print(sum(1 for v in out.values() if v), "of", len(out), "tickers with dates")
