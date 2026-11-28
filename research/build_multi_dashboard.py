"""Static snapshot of the multi-ticker dashboard at the last close (no live feed):
signals from the latest daily closes, gate from history, track record from results/multi_book.json.
    python research/build_multi_dashboard.py [--csv]   -> dashboards/multi/index.html"""
import json, logging, sys
from datetime import datetime, timezone
from pathlib import Path
import pandas as pd
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); logging.disable(logging.CRITICAL)
from spreadgrid.brokers.paper import PaperBroker
from spreadgrid.config import load_config
from spreadgrid.live_multi import ticker_pnl
from spreadgrid.multi import MultiEngine, rolling_gate

ETFS = {"QQQ", "SMH", "SPY", "IEF", "XLK", "SOXX"}
if "--csv" in sys.argv:
    px = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True).loc["2001":]
else:
    import yfinance as yf
    uni0 = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, nrows=1).columns.tolist()
    px = yf.download(uni0, period="max", interval="1d", auto_adjust=True, progress=False)["Close"].loc["2001":]
    px.index = pd.to_datetime(px.index).tz_localize(None)
uni = [c for c in px.columns if c not in ETFS and px[c].notna().sum() > 600]
base = load_config(ROOT / "config/mu_qqq_daily.toml", mode="backtest", costs={"bars_per_year": 252})
pnl = ticker_pnl(base, px, uni)
allowed = rolling_gate(pnl, px.index[-1] + pd.Timedelta(days=1))
eng = MultiEngine(base, uni, PaperBroker(base.costs), allowed=allowed, record=False)
eng.warmup(px.iloc[:-1])
last = {k: float(v) for k, v in px.iloc[-1].items() if v == v}
track = json.load(open(ROOT / "results/multi_book.json"))
data = {"meta": {"hedge": "QQQ", "tickers": uni, "allowed": sorted(allowed), "capital": 100000,
                 "unit_notional": base.spread.unit_notional, "lookback": base.spread.lookback,
                 "entry_z": list(base.spread.entry_z), "exit_z": base.spread.exit_z},
        "live": {"ts": str(px.index[-1].date()), "prices": last, "z": eng.provisional(last), "feed": "daily close"},
        "state": {"equity": 100000 + track["since_2015"]["pnl"] * 0, "book": {k: v for k, v in track["book_now"].items()},
                  "ts": str(px.index[-1].date())},
        "gate": {"allowed": sorted(allowed), "trailing_sharpe": {t: float(pnl[t].mean() / pnl[t].std() * 252 ** .5)
                                                                for t in pnl if pnl[t].std() > 0}},
        "track": track}
data["state"]["equity"] = 100000.0 + track["since_2009"]["pnl"]     # backtest book, $100k from 2009
tpl = (ROOT / "spreadgrid/dashboard/multi.html").read_text()
html = tpl.replace("<script>\n{", "<script>window.__MULTI__=" + json.dumps(data, default=float).replace("</", "<\\/").replace("NaN", "null") + ";</script>\n<script>\n{", 1)
(ROOT / "dashboards/multi").mkdir(parents=True, exist_ok=True)
(ROOT / "dashboards/multi/index.html").write_text(html)
print("multi dashboard ->", len(html), "allowed:", sorted(allowed))
