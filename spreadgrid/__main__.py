"""Command line.

  python -m spreadgrid scan     --universe MU,AMD,SNDK,NVDA --interval 1d
  python -m spreadgrid backtest --target MU --strategy both --interval 1d
  python -m spreadgrid paper    --config config/mu_qqq.toml
  python -m spreadgrid live     --config config/mu_qqq.toml      (IBKR, after paper)
  python -m spreadgrid status   --db state/spreadgrid.db
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from pathlib import Path

import pandas as pd

from .config import load_config
from .feeds.base import INTERVAL_BARS_PER_YEAR
from .feeds.providers import make_history


def _setup_logging(verbose: bool, logfile: str | None = None):
    handlers = [logging.StreamHandler(sys.stdout)]
    if logfile:
        Path(logfile).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(logfile))
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", handlers=handlers)


def _fmt(d: dict) -> str:
    return "\n".join(f"  {k:<24} {v:.4f}" if isinstance(v, float) else f"  {k:<24} {v}" for k, v in d.items())


def cmd_scan(a):
    cfg = load_config(a.config) if a.config else load_config()
    uni = [s.strip().upper() for s in a.universe.split(",") if s.strip()]
    hist = make_history(a.source or cfg.data.history, cfg.data.csv_dir)
    syms = list(dict.fromkeys(uni + [cfg.hedge] + ([cfg.bond] if cfg.bond else [])))
    px = hist.history_many(syms, a.interval, a.bars)
    from .scanner import scan
    cfg.costs.bars_per_year = INTERVAL_BARS_PER_YEAR.get(a.interval, 252)
    res = scan(cfg, px, uni, a.interval, a.min_oos_sharpe)
    cols = ["ticker", "score", "recommended_mode", "beta_now", "beta_median", "beta_stability", "corr",
            "up_mult", "dn_mult", "same_dir", "half_life", "ief_beta", "mea_oos_sharpe", "mom_oos_sharpe"]
    pd.set_option("display.width", 250)
    print(res[[c for c in cols if c in res]].round(2).to_string(index=False))
    out = Path(a.out) / f"scan_{a.interval}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    res.to_csv(out, index=False)
    print(f"\nfull table -> {out}")


def cmd_backtest(a):
    from .backtest import run_backtest
    cfg = load_config(a.config) if a.config else load_config()
    if a.target:
        cfg.target = a.target.upper()
    if a.mode_spread:
        cfg.spread.mode = a.mode_spread
    cfg.costs.bars_per_year = INTERVAL_BARS_PER_YEAR.get(a.interval, 252)
    hist = make_history(a.source or cfg.data.history, cfg.data.csv_dir)
    syms = list(dict.fromkeys([cfg.target, cfg.hedge, *cfg.extra_hedges] + ([cfg.bond] if cfg.bond else [])))
    px = hist.history_many(syms, a.interval, a.bars)
    strategies = ["leg_grid", "spread_grid"] if a.strategy == "both" else [a.strategy]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for st in strategies:
        cfg.strategy = st
        cfg.risk.max_drawdown_pct = 1.0 if a.no_kill else cfg.risk.max_drawdown_pct
        r = run_backtest(cfg, px, a.start, a.end)
        print(f"\n== {cfg.target}/{cfg.hedge} {st} ({a.interval}, {len(r['history'])} bars)")
        print(_fmt(r["stats"]))
        r["history"].to_csv(out / f"bt_{cfg.target}_{st}_{a.interval}.csv")


def cmd_run(a, mode):
    from .live import run_live
    cfg = load_config(a.config, mode=mode) if a.config else load_config(mode=mode)
    if a.target:
        cfg.target = a.target.upper()
    if mode == "live" and cfg.broker == "paper":
        sys.exit("live mode needs broker = \"ibkr\" in the config")
    _setup_logging(a.verbose, f"logs/{cfg.target}_{mode}.log")
    run_live(cfg, force=a.force, flatten_on_exit=a.flatten_on_exit)


def cmd_status(a):
    db = sqlite3.connect(a.db)
    kv = dict(db.execute("SELECT k, v FROM kv").fetchall())
    print("book:", kv.get("book"))
    print("strategy:", kv.get("strategy_state"))
    eq = db.execute("SELECT ts, equity, gross, net FROM equity ORDER BY ts DESC LIMIT 1").fetchone()
    print("last mark:", eq)
    print("\nlast decisions:")
    for r in db.execute("SELECT ts, reason, levels, target_qty FROM decisions ORDER BY id DESC LIMIT 10"):
        print("  ", r)
    print("\nrecent orders:")
    for r in db.execute("SELECT ts, symbol, side, qty, status, filled, avg_px, reason FROM orders ORDER BY ts DESC LIMIT 10"):
        print("  ", r)


def main(argv=None):
    p = argparse.ArgumentParser(prog="spreadgrid")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="beta scores + walk-forward eligibility for a universe")
    s.add_argument("--universe", required=True)
    s.add_argument("--interval", default="1d")
    s.add_argument("--bars", type=int, default=2500)
    s.add_argument("--source")
    s.add_argument("--config")
    s.add_argument("--min-oos-sharpe", type=float, default=0.3)
    s.add_argument("--out", default="reports")

    b = sub.add_parser("backtest")
    b.add_argument("--target")
    b.add_argument("--strategy", default="both", choices=["both", "leg_grid", "spread_grid"])
    b.add_argument("--mode-spread", choices=["mean_reversion", "momentum"])
    b.add_argument("--interval", default="1d")
    b.add_argument("--bars", type=int, default=5000)
    b.add_argument("--source")
    b.add_argument("--config")
    b.add_argument("--start")
    b.add_argument("--end")
    b.add_argument("--no-kill", action="store_true", help="disable drawdown kill switch (research)")
    b.add_argument("--out", default="reports")

    for name in ("paper", "live"):
        r = sub.add_parser(name)
        r.add_argument("--config")
        r.add_argument("--target")
        r.add_argument("--force", action="store_true", help="trade even if walk-forward gate fails")
        r.add_argument("--flatten-on-exit", action="store_true")
        r.add_argument("-v", "--verbose", action="store_true")

    st = sub.add_parser("status")
    st.add_argument("--db", default="state/spreadgrid.db")

    a = p.parse_args(argv)
    if a.cmd in ("scan", "backtest"):
        _setup_logging(False)
        logging.getLogger("spreadgrid.risk").setLevel(logging.ERROR)
        logging.getLogger("spreadgrid.oms").setLevel(logging.ERROR)
    {"scan": cmd_scan, "backtest": cmd_backtest, "status": cmd_status,
     "paper": lambda x: cmd_run(x, "paper"), "live": lambda x: cmd_run(x, "live")}[a.cmd](a)


if __name__ == "__main__":
    main()
