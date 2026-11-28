"""Netted multi-ticker book through MultiEngine (one QQQ hedge), rolling yearly gate, $100k.
    python research/multi_book_backtest.py  -> results/multi_book.json"""
import json, logging, math, sys
from pathlib import Path
import pandas as pd
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); logging.disable(logging.CRITICAL)
from spreadgrid.brokers.paper import PaperBroker
from spreadgrid.config import load_config
from spreadgrid.live_multi import ticker_pnl
from spreadgrid.multi import MultiEngine, rolling_gate

px = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True).loc["2001":]
ETFS = {"QQQ", "SMH", "SPY", "IEF", "XLK", "SOXX"}
uni = [c for c in px.columns if c not in ETFS and px[c].notna().sum() > 600]
base = load_config(ROOT / "config/mu_qqq_daily.toml", mode="backtest", costs={"bars_per_year": 252},
                   risk={"capital": 100000, "max_drawdown_pct": 1.0, "max_daily_loss_pct": 0.99, "max_symbol_notional": 10**6,
                         "max_order_notional": 10**6, "max_gross_leverage": 10, "max_orders_per_min": 10**6})
pnl = ticker_pnl(base, px, uni)
eng = MultiEngine(base, uni, PaperBroker(base.costs, fill_on_submit=False), allowed=set(), record=True)
eng.warmup(px.loc[:"2008-12-31"])
year = None
for ts, row in px.loc["2009":].iterrows():
    if ts.year != year:
        year = ts.year
        eng.allowed = rolling_gate(pnl, pd.Timestamp(f"{year}-01-01"))
    eng.on_bar(ts.to_pydatetime(), {k: float(v) for k, v in row.items() if v == v})
h = pd.DataFrame(eng.history).set_index("ts")
e = h.equity
def seg(a):
    x = e.loc[a:]; base0 = e.loc[:str(int(a) - 1)].iloc[-1] if a > "2009" else 100000
    r = x.diff().dropna() / 1e5
    y = x.groupby(x.index.year).last().diff(); y.iloc[0] = x.groupby(x.index.year).last().iloc[0] - base0
    return {"pnl": float(x.iloc[-1] - base0), "sharpe": float(r.mean() / r.std() * math.sqrt(252)),
            "max_dd": float((x - x.cummax()).min()), "losing_years": int((y < 0).sum()), "years": int(len(y)),
            "yearly": {int(k): float(v) for k, v in y.items()}}
m = e.loc["2026"].resample("ME").last()
prev = pd.concat([pd.Series([e.loc[:"2025"].iloc[-1]], index=[pd.Timestamp("2025-12-31")]), m]).diff().dropna()
out = {"since_2009": seg("2009"), "since_2015": seg("2015"),
       "monthly_2026": [[str(k.date())[:7], float(v)] for k, v in prev.items()],
       "max_pairs_open": int(h.pairs_open.max()), "avg_pairs_open": float(h.pairs_open.mean()),
       "max_gross": float(h.gross.max()), "allowed_2026": sorted(rolling_gate(pnl, pd.Timestamp("2026-01-01"))),
       "allowed_now": sorted(rolling_gate(pnl, px.index[-1] + pd.Timedelta(days=1))),
       "equity_weekly": [[str(t.date()), float(v)] for t, v in e.resample("W-FRI").last().items()],
       "book_now": eng.pf.qtys(), "fills": eng.pf.n_fills}
json.dump(out, open(ROOT / "results/multi_book.json", "w"), indent=1)
print(json.dumps({k: v for k, v in out.items() if k != "equity_weekly"}, indent=1))
