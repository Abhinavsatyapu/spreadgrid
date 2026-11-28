"""Run the daily MU/QQQ z-score rules on EVERY ticker in the universe vs QQQ.

Honest selection: a ticker joins the live book only if its own track record BEFORE that year
passes (rolling, expanding window, re-checked every January). Reports:
  * per-ticker results (2003-14 in-sample, 2015-26 out-of-sample)
  * book of ALL tickers vs book of tickers SELECTED by the rolling gate
    python research/multi_ticker_study.py   -> results/multi_ticker_*.csv/json
"""
import json
import logging
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
logging.disable(logging.CRITICAL)
from spreadgrid.backtest import run_backtest      # noqa: E402
from spreadgrid.config import load_config         # noqa: E402

ETFS = {"QQQ", "SMH", "SPY", "IEF", "XLK", "SOXX"}
GATE_SHARPE = 0.3          # trailing Sharpe needed to be traded next year
MIN_YEARS = 3


def sharpe(x):
    x = x.dropna()
    return float(x.mean() / x.std() * math.sqrt(252)) if len(x) > 60 and x.std() > 0 else float("nan")


def main():
    t0 = time.time()
    px = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True).loc["2001":]
    tickers = [c for c in px.columns if c not in ETFS and px[c].notna().sum() > 600]
    pnl, pos, rows = {}, {}, []
    for t in tickers:
        d = px[[t, "QQQ", "IEF"]].dropna(subset=[t, "QQQ"])
        cfg = load_config(ROOT / "config/mu_qqq_daily.toml", mode="backtest", target=t,
                          costs={"bars_per_year": 252},
                          risk={"max_drawdown_pct": 1.0, "max_daily_loss_pct": 0.99, "max_symbol_notional": 10**7,
                                "max_order_notional": 10**7, "max_gross_leverage": 100, "max_orders_per_min": 10**6})
        h = run_backtest(cfg, d)["history"]
        p = h["equity"].diff().fillna(0)
        pnl[t], pos[t] = p, (h["q_" + t] != 0).astype(int)
        a, b = p.loc["2003":"2014"], p.loc["2015":]
        rows.append({"ticker": t, "start": str(d.index[0].date()), "sr_03_14": sharpe(a), "sr_15_26": sharpe(b),
                     "pnl_15_26": float(b.sum()), "pnl_2026": float(p.loc["2026"].sum()),
                     "in_mkt_15_26": float(pos[t].loc["2015":].mean())})
        print(f"{t:6s} {rows[-1]['sr_03_14']:+.2f} {rows[-1]['sr_15_26']:+.2f} {b.sum():+9,.0f}  ({time.time() - t0:.0f}s)", flush=True)
    P = pd.DataFrame(pnl).fillna(0)
    POS = pd.DataFrame(pos).fillna(0)
    R = pd.DataFrame(rows).sort_values("sr_15_26", ascending=False)

    # rolling gate: each January, trade tickers whose trailing (all prior years, >= MIN_YEARS) Sharpe >= gate
    sel = pd.DataFrame(0, index=P.index, columns=P.columns)
    picks = {}
    for y in range(2008, P.index[-1].year + 1):
        hist = P.loc[:f"{y - 1}-12-31"]
        ok = [t for t in P.columns if hist[t].ne(0).sum() > 252 * MIN_YEARS and sharpe(hist[t]) >= GATE_SHARPE]
        picks[y] = ok
        sel.loc[f"{y}-01-01":f"{y}-12-31", ok] = 1
    book_all, book_sel = P.sum(axis=1), (P * sel).sum(axis=1)
    conc_all, conc_sel = POS.sum(axis=1), (POS * sel).sum(axis=1)

    def stats(s, conc, a="2015", b=None):
        x = s.loc[a:b]
        eq = x.cumsum()
        yearly = x.groupby(x.index.year).sum()
        return {"pnl": float(x.sum()), "sharpe": sharpe(x), "max_dd": float((eq - eq.cummax()).min()),
                "losing_years": int((yearly < 0).sum()), "years": int(len(yearly)),
                "avg_pairs_open": float(conc.loc[a:b].mean()), "max_pairs_open": int(conc.loc[a:b].max())}

    month26 = {k: [[str(m.date())[:7], float(v)] for m, v in s.loc["2026"].resample("ME").sum().items()]
               for k, s in (("all", book_all), ("selected", book_sel))}
    out = {"tickers": len(tickers), "gate_sharpe": GATE_SHARPE,
           "book_all_2015": stats(book_all, conc_all), "book_selected_2015": stats(book_sel, conc_sel),
           "book_all_2009": stats(book_all, conc_all, "2009"), "book_selected_2009": stats(book_sel, conc_sel, "2009"),
           "monthly_2026": month26, "picks": {str(k): v for k, v in picks.items()},
           "yearly": {k: {int(y): float(v) for y, v in s.loc["2009":].groupby(s.loc["2009":].index.year).sum().items()}
                      for k, s in (("all", book_all), ("selected", book_sel))},
           "equity_weekly": {k: [[str(t.date()), float(v)] for t, v in s.loc["2009":].cumsum().resample("W-FRI").last().items()]
                             for k, s in (("all", book_all), ("selected", book_sel))}}
    (ROOT / "results").mkdir(exist_ok=True)
    R.to_csv(ROOT / "results/multi_ticker_per_ticker.csv", index=False)
    json.dump(out, open(ROOT / "results/multi_ticker_study.json", "w"), indent=1, default=float)
    print(R.round(2).to_string(index=False))
    print(json.dumps({k: out[k] for k in ("book_all_2015", "book_selected_2015", "book_all_2009", "book_selected_2009")}, indent=1))
    print("2026 picks:", picks.get(2026))


if __name__ == "__main__":
    main()
