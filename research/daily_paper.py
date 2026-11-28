"""Daily paper trading for config/mu_qqq_daily.toml — run once per US trading day after the close.

Stateless and reproducible: it pulls fresh daily closes, warms the signal up on history before
PAPER_START, then trades a $100k paper account from PAPER_START to the latest close through the
real Engine (orders decided at a close fill at the next close, with slippage and commission).
Writes results/paper_mu_qqq.json and dashboards/paper/index.html.

    python research/daily_paper.py            # yfinance (GitHub Actions / your machine)
    python research/daily_paper.py --csv      # offline: data/universe/close_1d.csv
"""
import json
import logging
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
logging.disable(logging.WARNING)
from spreadgrid.backtest import run_backtest              # noqa: E402
from spreadgrid.brokers.paper import PaperBroker          # noqa: E402
from spreadgrid.config import load_config                 # noqa: E402
from spreadgrid.engine import Engine                      # noqa: E402

PAPER_START = "2026-11-30"
CFG = ROOT / "config/mu_qqq_daily.toml"


def prices(offline: bool) -> pd.DataFrame:
    if offline:
        return pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True)[["MU", "QQQ", "IEF"]]
    import yfinance as yf
    df = yf.download(["MU", "QQQ", "IEF"], period="max", interval="1d", auto_adjust=True, progress=False)["Close"]
    df.index = pd.to_datetime(df.index).tz_localize(None)
    return df[["MU", "QQQ", "IEF"]]


def research_cfg():
    return load_config(CFG, mode="backtest", costs={"bars_per_year": 252},
                       risk={"max_drawdown_pct": 1.0, "max_daily_loss_pct": 0.99, "max_symbol_notional": 10**6,
                             "max_order_notional": 10**6, "max_gross_leverage": 10, "max_orders_per_min": 10**6})


def main():
    px = prices("--csv" in sys.argv).loc["2001":].dropna(subset=["MU", "QQQ"])
    last = px.index[-1]

    # ---- 1) paper account from PAPER_START
    cfg = load_config(CFG, mode="backtest", costs={"bars_per_year": 252})
    cfg.risk.max_orders_per_min = 10**6
    broker = PaperBroker(cfg.costs, fill_on_submit=False)       # decide at close, fill next close
    eng = Engine(cfg, broker, record=True)
    eng.warmup(px.loc[:pd.Timestamp(PAPER_START) - pd.Timedelta(days=1)])
    for ts, row in px.loc[PAPER_START:].iterrows():
        eng.on_bar(ts.to_pydatetime(), {k: float(v) for k, v in row.items() if pd.notna(v)})
    hist = pd.DataFrame(eng.history).set_index("ts") if eng.history else pd.DataFrame()
    # ---- 2) the same rules over full history, for context
    bt = run_backtest(research_cfg(), px)["history"]
    e = bt["equity"]
    # today's signal = decision on the latest close (same rules); fills happen at the next close
    z, beta = float(bt["z"].iloc[-1]), float(bt["beta"].iloc[-1])
    want = int(bt["levels"].iloc[-1]) > 0
    holding = (eng.pf.qty("MU") != 0) if not hist.empty else int(bt["q_MU"].iloc[-1]) != 0
    lp = px.iloc[-1]
    n_mu = int(round(cfg.spread.unit_notional / lp.MU))
    n_q = int(round(cfg.spread.unit_notional / lp.QQQ))
    if want and not holding:
        action = f"BUY {n_mu} MU + SHORT {n_q} QQQ at the next close"
    elif holding and not want:
        action = "CLOSE both legs at the next close"
    elif holding:
        action = "HOLD long MU / short QQQ"
    else:
        action = f"NO POSITION (z {z:+.2f} is below +{cfg.spread.entry_z[0]:.1f})"
    since15 = e.loc["2015":]
    base14 = e.loc[:"2014"].iloc[-1]
    m26 = e.loc["2026"].resample("ME").last()
    prev = pd.concat([pd.Series([e.loc[:"2025"].iloc[-1]], index=[pd.Timestamp("2025-12-31")]), m26]).diff().dropna()
    r = since15.diff().dropna() / 100_000
    sig = bt.loc[bt.index[-504]:, ["z", "beta"]].reset_index()
    trades = []
    pos_prev = 0
    for ts, row in bt.loc["2015":].iterrows():
        if (row["q_MU"] != 0) != (pos_prev != 0):
            trades.append({"date": str(ts.date()), "side": "OPEN" if row["q_MU"] else "CLOSE",
                           "mu": int(row["q_MU"]), "qqq": int(row["q_QQQ"]), "equity": float(row["equity"])})
        pos_prev = row["q_MU"]
    pnl_trades = []
    for a, b in zip(trades, trades[1:]):
        if a["side"] == "OPEN" and b["side"] == "CLOSE":
            pnl_trades.append({"open": a["date"], "close": b["date"], "pnl": b["equity"] - a["equity"]})

    out = {
        "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), "last_close": str(last.date()),
        "paper_start": PAPER_START,
        "rules": {"lookback_days": cfg.spread.lookback, "entry_z": cfg.spread.entry_z[0], "exit_z": cfg.spread.exit_z,
                  "leg_usd": cfg.spread.unit_notional},
        "today": {"z": z, "beta": beta, "mu": float(px.MU.iloc[-1]), "qqq": float(px.QQQ.iloc[-1]), "action": action},
        "paper": {"equity": eng.pf.equity(eng.last_prices) if eng.last_prices else 100_000.0,
                  "positions": {s: [p.qty, p.avg_price] for s, p in eng.pf.positions.items() if p.qty},
                  "equity_curve": [] if hist.empty else [[str(t.date()), float(v)] for t, v in hist["equity"].items()],
                  "fills": eng.pf.n_fills},
        "backtest": {"pnl_2015": float(since15.iloc[-1] - base14),
                     "sharpe_2015": float(r.mean() / r.std() * math.sqrt(252)),
                     "max_dd_2015": float((since15 - since15.cummax()).min()),
                     "equity_weekly": [[str(t.date()), float(v)] for t, v in since15.resample("W-FRI").last().items()],
                     "monthly_2026": [[str(t.date())[:7], float(v)] for t, v in prev.items()],
                     "yearly": [[int(y), float(v)] for y, v in since15.groupby(since15.index.year).last()
                                .diff().fillna(since15.groupby(since15.index.year).last().iloc[0] - base14).items()],
                     "trades": pnl_trades[-40:], "win_rate": (sum(t["pnl"] > 0 for t in pnl_trades) / len(pnl_trades)) if pnl_trades else None},
        "z_2y": [[str(t.date()), None if pd.isna(a) else float(a), None if pd.isna(b) else float(b)]
                 for t, a, b in zip(sig["ts"], sig["z"], sig["beta"])],
    }
    (ROOT / "results").mkdir(exist_ok=True)
    json.dump(out, open(ROOT / "results/paper_mu_qqq.json", "w"), indent=1, default=float)
    tpl = (ROOT / "research/paper_dashboard_template.html").read_text()
    (ROOT / "dashboards/paper").mkdir(parents=True, exist_ok=True)
    (ROOT / "dashboards/paper/index.html").write_text(
        tpl.replace("__DATA__", json.dumps(out, default=float).replace("</", "<\\/").replace("NaN", "null")))
    print(json.dumps({k: out[k] for k in ("last_close", "today")}, default=float),
          "| paper equity", round(out["paper"]["equity"], 2))


if __name__ == "__main__":
    main()
