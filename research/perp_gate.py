"""Precompute the gate for the perp live engine (so a small free server starts fast).
    python research/perp_gate.py  -> results/perp_gate.json"""
import json, logging, sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); logging.disable(logging.CRITICAL)
from spreadgrid.config import load_config
from spreadgrid.feeds.hyperliquid import DEFAULT_MAP
from spreadgrid.live_multi import ticker_pnl
from spreadgrid.multi import rolling_gate
px = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True)
cfg = load_config(ROOT / "config/mu_qqq_daily.toml", mode="paper")
tickers = [t for t in DEFAULT_MAP if t not in ("QQQ", "SMH") and t in px]
pnl = ticker_pnl(cfg, px.loc["2001":], tickers)
allowed = rolling_gate(pnl, pd.Timestamp(datetime.now(ZoneInfo("America/New_York")).date()))
out = {"asof": str(px.index[-1].date()), "tickers": tickers, "allowed": sorted(allowed),
       "trailing_sharpe": {t: float(pnl[t].mean() / pnl[t].std() * 252 ** .5) for t in pnl if pnl[t].std() > 0}}
json.dump(out, open(ROOT / "results/perp_gate.json", "w"), indent=1)
print(out["asof"], out["allowed"])
