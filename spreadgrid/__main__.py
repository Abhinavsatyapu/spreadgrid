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
import os
import logging
import sqlite3
import sys
from pathlib import Path

import pandas as pd

from .config import load_config

ROOT = Path(__file__).resolve().parent.parent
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


def cmd_dashboard(a):
    from .dashboard.server import serve
    _setup_logging(False)
    srv = serve([d.strip() for d in a.db.split(",") if d.strip()], a.port, a.results, a.host)
    srv.serve_forever()


def cmd_replay(a):
    """Backtest into a journal so the dashboard can show it (demo / post-trade review)."""
    from .backtest import run_backtest
    from .journal import Journal
    cfg = load_config(a.config) if a.config else load_config()
    if a.target:
        cfg.target = a.target.upper()
    cfg.data.interval = a.interval
    cfg.costs.bars_per_year = INTERVAL_BARS_PER_YEAR.get(a.interval, 252)
    hist = make_history(a.source or cfg.data.history, cfg.data.csv_dir)
    syms = list(dict.fromkeys([cfg.target, cfg.hedge, *cfg.extra_hedges] + ([cfg.bond] if cfg.bond else [])))
    px = hist.history_many(syms, a.interval, a.bars)
    Path(a.db).unlink(missing_ok=True)
    r = run_backtest(cfg, px, a.start, a.end, journal=Journal(a.db))
    print(_fmt(r["stats"]))
    print(f"journal -> {a.db}   view: python -m spreadgrid dashboard --db {a.db}")


def cmd_serve(a):
    """Engine + dashboard in one process (for Render / a single VM)."""
    import threading
    from .dashboard.server import serve
    from .live import run_live
    cfg = load_config(a.config, mode=a.mode)
    _setup_logging(a.verbose, f"logs/{cfg.target}_{a.mode}.log")
    port = int(os.environ.get("PORT", a.port))
    srv = serve([cfg.db_path], port, a.results, "0.0.0.0" if os.environ.get("SG_ADMIN_PASSWORD") else "127.0.0.1")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    run_live(cfg, force=a.force)


def cmd_multi(a):
    from .live_multi import run_multi
    cfg = load_config(a.config, mode=a.mode)
    if a.broker:
        cfg.broker = a.broker
    cfg.db_path = a.db or cfg.db_path.replace(".db", "_multi.db")
    uni = [s.strip().upper() for s in (open(a.universe_file).read().replace("\n", ",").split(",")
                                        if a.universe_file else a.universe.split(",")) if s.strip()]
    _setup_logging(a.verbose, f"logs/multi_{a.mode}.log")
    run_multi(cfg, uni, a.feed, a.gate, a.poll)


def cmd_perp(a):
    if os.environ.get("SG_ENTRY") == "grid-serve":  # Render service whose start command is still `perp --serve`
        return cmd_grid_serve(argparse.Namespace(db="state/grid_paper.db", pairs=os.environ.get("SG_PAIRS"),
                                                 port=a.port, verbose=a.verbose))
    from .perp_live import PerpParams
    from .perp_run import run
    _setup_logging(a.verbose, "logs/perp_live.log")
    from .perp_run import load_live_params
    strategy = a.strategy or "beta_capture"
    if strategy == "anchored_grid":
        raise SystemExit("anchored_grid is research-only: no variant survived the walk-forward test "
                         "(results/anchored_grid.json, README). Backtest it with: python -m spreadgrid grid --help")
    rules = a.rules or ("config/momentum_long_rules.json" if strategy == "momentum_long" else None)
    if strategy == "beta_capture":
        from .perp_run import load_bc_rules
        bc, bar_s, p = load_bc_rules(a.rules, sizing=a.sizing, top_k=a.max_open,
                                     bond_filter=False if a.no_bond_filter else None,
                                     reverse=False if a.no_reverse else None)
        if a.unit is not None:
            p.unit = bc.unit_notional = a.unit
        if a.unit_shares is not None:
            p.unit_shares = p.hedge_shares = bc.unit_shares = a.unit_shares
        if a.hours:
            p.trade_hours = a.hours
        ov = {"bond_filter": bc.bond_filter, "reverse": bc.reverse, "top_k": bc.top_k, "sizing": bc.sizing}
        if a.confirm_min is not None:
            ov["confirm"] = max(1, int(round(a.confirm_min * 60 / bar_s)))
        run(a.config, a.db, a.serve, a.port, [t.strip().upper() for t in a.tickers.split(",")] if a.tickers else None,
            p, strategy="beta_capture", bc_rules=a.rules, bc_overrides=ov)
        return
    rules = a.rules or ("config/momentum_long_rules.json" if strategy == "momentum_long" else None)
    p = load_live_params(rules, entry_z=a.entry_z, exit_z=a.exit_z, trend_filter=True if a.trend else None,
                         confirm_s=a.confirm_min * 60 if a.confirm_min is not None else None,
                         unit=a.unit, trade_hours=a.hours, sizing=a.sizing, unit_shares=a.unit_shares,
                         hedge_shares=a.hedge_shares, max_open=a.max_open, use_ml=True if a.ml else None)
    run(a.config, a.db, a.serve, a.port, [t.strip().upper() for t in a.tickers.split(",")] if a.tickers else None, p,
        strategy="zscore")


def cmd_perp_replay(a):
    from .perp_run import load_live_params
    from .replay import replay
    _setup_logging(a.verbose, "logs/perp_replay.log")
    if a.strategy == "beta_capture":
        from .replay import replay_beta_capture
        e = replay_beta_capture(a.db, a.start if a.start != "2025-01-02" else None, a.end, a.rules, sizing=a.sizing)
        print(f"{len(e.trades)} closed trades, realized {sum(t['pnl'] for t in e.trades):+.2f}, open {e.n_open()}, "
              f"equity {e.live.get('equity', 0):,.2f} -> {a.db}")
        return
    rules = a.rules or ("config/momentum_long_rules.json" if a.strategy == "momentum_long" else None)
    p = load_live_params(rules, sizing=a.sizing, unit=a.unit, unit_shares=a.unit_shares, hedge_shares=a.hedge_shares,
                         trend_filter=True if a.trend else None)
    e = replay(a.db, a.start, a.end, p)
    tr = e.trades
    print(f"{len(tr)} closed trades, realized {sum(t['pnl'] for t in tr):+.2f}, open {e.n_open()}, "
          f"equity {e.live.get('equity', 0):,.2f} -> {a.db}")


def cmd_universe(a):
    from .universe import build
    _setup_logging(True, "logs/universe.log")
    d = build(min_corr=a.min_corr)
    print(f"{len(d['map']) - 1} equity perps mapped: {len(d['tradeable'])} tradeable, {len(d['watch_only'])} watch-only;"
          f" dropped {sorted(d['dropped'])}")


def cmd_ml_train(a):
    """Retrain the meta-label model on daily history + closed live paper trades; versioned artifact.
    The new version only becomes active if its purged walk-forward AUC beats `--min-auc`."""
    from .ml_train import retrain
    _setup_logging(a.verbose, "logs/ml_train.log")
    print(json.dumps(retrain(a.db, a.models, a.min_auc), indent=1, default=str))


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


def cmd_tick(a):
    import asyncio
    from .tick_live import build, measure_rtt
    _setup_logging(a.verbose)
    rules = json.load(open(a.rules))
    clock = a.clock or rules.get("default_clock", "1000T")
    eng, coins = build(active=clock, journal=a.db, rules_path=a.rules)
    for b in eng.books.values():
        if a.bond_filter:
            b.p.bond_filter = a.bond_filter == "on"
        if a.risk_on_only:
            b.p.reverse = False
    if not a.no_rtt:
        try:
            eng.rtt = measure_rtt(20)
            logging.getLogger("spreadgrid.tick").info("RTT to Hyperliquid: %s", eng.rtt)
        except Exception as e:
            logging.getLogger("spreadgrid.tick").warning("RTT measurement failed: %s", e)
    logging.getLogger("spreadgrid.tick").info("tick engine: %d names, clocks %s, active %s, PAPER ONLY",
                                              len(eng.names), list(eng.books), eng.active)
    asyncio.run(eng.run(coins, seconds=a.minutes * 60 if a.minutes else None))
    print(json.dumps(eng.lat.summary(), indent=1))


def _amt(s: str):
    s = str(s).strip()
    if s.endswith("%"):
        return "pct", float(s[:-1]) / 100
    return "usd", float(s.lstrip("$") or 0)


def cmd_grid(a):
    import numpy as np
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, os.path.join(root, "research"))
    from grid_search import COSTS, Panel, summarize
    from .anchored_grid import GridParams, levels, run_grid
    D = Panel(a.dataset)
    sm, st = _amt(a.step)
    tm, tg = _amt(a.target)
    _, sp = _amt(a.stop)
    p = GridParams(step=st, step_mode=sm, target=tg, target_mode=tm, max_levels=a.max_levels, stop=sp,
                   reset_bars=a.reset_bars, mode=a.mode, fill=a.fill, through_bp=a.through_bp, miss_p=a.miss,
                   sides=a.sides, select=a.select, anchor=a.anchor)
    on, off = D.selection(p.select, D.beta_win[0])
    i0 = int(np.searchsorted(D.idx, pd.Timestamp(a.start, tz=D.idx.tz))) if a.start else 0
    pnl, T = run_grid(D.P, D.Q, on, off, p, COSTS, D.bpy, window=(i0, D.n - 1))
    D.oos_start = D.idx[i0]
    s = summarize(D, pnl, T, [], 1)
    s.pop("_d"); s.pop("curve"); s.pop("picks")
    print(json.dumps({"params": p.to_dict(), "dataset": a.dataset, "from": str(D.idx[i0]),
                      "levels": levels(a.anchor or float(D.Q[i0]), p), **s}, indent=1, default=str))


def cmd_betas(a):
    from .dashboard.server import beta_board
    b = beta_board(a.db, top=a.top)
    if a.json:
        print(json.dumps(b, indent=1, default=str)); return
    print(f"beta leaderboard vs QQQ (1 share : 1 share) - {b.get('source')} - QQQ {b.get('qqq', float('nan')):.2f}")
    print(f"{'ticker':8s}{'px':>9s}{'beta':>7s}{'up':>7s}{'down':>7s}{'corr':>6s}{'stab':>6s}{'$beta':>7s}"
          f"{'cap+1%':>8s}{'cap-1%':>8s}")
    f = lambda x, w, d=2: f"{x:{w}.{d}f}" if isinstance(x, (int, float)) else " " * (w - 1) + "-"
    for r in b.get("rows", []):
        print(f"{r['ticker']:8s}{f(r['px'], 9)}{f(r['beta'], 7)}{f(r['beta_up'], 7)}{f(r['beta_dn'], 7)}{f(r['corr'], 6)}"
              f"{f(r['stability'], 6)}{f(r['dollar_beta'], 7)}{f(r['capture_long_per_1pct'], 8)}{f(r['capture_short_per_1pct'], 8)}")
    print("best long pick (QQQ up-level):", b.get("best_long"))
    print("best short pick (QQQ down-level):", b.get("best_short"))


def cmd_grid_live(a):
    _setup_logging(a.verbose)
    from .grid_live import main as gl
    gl(a.db, [t.strip().upper() for t in a.pairs.split(",")] if a.pairs else None)


def cmd_grid_serve(a):
    """Render / any host: grid dashboard on 0.0.0.0:$PORT (password required) + the PAPER grid-live engine."""
    import threading
    _setup_logging(a.verbose)
    # Auth is fail-closed: the dashboard starts even if no secrets are set and returns 401
    # until SG_ADMIN_PASSWORD / SG_GUEST_PASSWORD, SG_*_PW_HASH, or config/dash_auth.json is present.
    from .dashboard import server
    db = str(ROOT / a.db) if not Path(a.db).is_absolute() else a.db
    server.GRID_DB = Path(db)
    from .persist import GridPgMirror
    mirror = GridPgMirror.from_env() or False      # restore BEFORE the dashboard reads the journal
    if mirror:
        try:
            mirror.restore(db)
        except Exception as e:  # noqa: BLE001  (never block the paper engine on the mirror)
            logging.getLogger("spreadgrid").error("Postgres restore failed (%r); starting fresh, mirroring on", e)
    srv = server.serve([db], int(os.environ.get("PORT", a.port)), str(ROOT / "results"), "0.0.0.0")
    threading.Thread(target=srv.serve_forever, name="dashboard", daemon=True).start()
    from .grid_live import main as gl
    # feed: shared REST poller (default here; Hyperliquid allows 15 websockets per IP and Render's free plan
    # shares its IP). SG_FEED=ws restores the old per-engine websocket. The box runs grid-live (websocket).
    hub = None
    if os.environ.get("SG_FEED", "rest") != "ws":
        from .feed_hub import shared
        hub = shared()
    server.INPROC["feed"] = hub
    t = threading.Thread(target=gl, args=(db, [x.strip().upper() for x in a.pairs.split(",")] if a.pairs else None,
                                          mirror or False, True, hub), name="grid-engine", daemon=True)
    server.INPROC.update(engine=t, host=os.environ.get("RENDER_SERVICE_NAME") or "this host")
    t.start()
    try:
        _statarb_thread(hub)
    except Exception as e:  # noqa: BLE001  (stat-arb is optional; the grid keeps running)
        logging.getLogger("spreadgrid").error("stat-arb engine not started: %r", e)
    while True:                                  # engine thread dies -> exit so the host restarts us
        t.join(60)
        if not t.is_alive():
            raise SystemExit("grid engine stopped")


def cmd_statarb_live(a):
    """Stat-arb v2 PAPER engine (separate process / journal; never touches the grid)."""
    _setup_logging(a.verbose)
    from .statarb_live import main as sa
    sa(a.db, False if a.no_mirror else None)


def _statarb_thread(hub=None):
    """grid-serve add-on: run the stat-arb PAPER engine in a supervised daemon thread. Any failure here is logged
    and retried; it never stops the process or touches the grid engine / journal. Disable with SG_STATARB=0."""
    import threading
    import time as _t
    log = logging.getLogger("spreadgrid.statarb")
    if os.environ.get("SG_STATARB", "1") == "0":
        log.info("stat-arb engine disabled (SG_STATARB=0)")
        return None

    def run():
        while True:
            try:
                from .statarb_live import main as sa
                sa(os.environ.get("SG_STATARB_DB") or "state/statarb_paper.db",
                   fetch_mids_fn=hub.fetch_mids if hub is not None else None)
            except Exception as e:  # noqa: BLE001
                log.exception("stat-arb engine crashed (%r); restarting in 120 s (grid unaffected)", e)
            _t.sleep(120)
    # shared egress IP (Render): pace the start-up candle backfill (~67 x weight 20) to ~500 weight/min so it
    # plus the shared feed hub (~280/min) stays under Hyperliquid's 1200/min per-IP budget
    os.environ.setdefault("SG_BACKFILL_PACE_S", "2.5")
    t = threading.Thread(target=run, name="statarb-engine", daemon=True)
    try:
        from .dashboard import server
        server.INPROC["statarb"] = t
    except Exception:  # noqa: BLE001
        pass
    t.start()
    return t


def cmd_tick_rtt(a):
    from .tick_live import measure_rtt
    print(json.dumps(measure_rtt(a.n), indent=1))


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

    d = sub.add_parser("dashboard", help="web dashboard over one or more engine journals")
    d.add_argument("--db", default="state/spreadgrid.db", help="comma-separated journals, one per book")
    d.add_argument("--port", type=int, default=8080)
    d.add_argument("--host")
    d.add_argument("--results", default="results")

    rp = sub.add_parser("replay", help="backtest into a journal for the dashboard")
    rp.add_argument("--config")
    rp.add_argument("--target")
    rp.add_argument("--interval", default="1wk")
    rp.add_argument("--bars", type=int, default=5000)
    rp.add_argument("--source")
    rp.add_argument("--start")
    rp.add_argument("--end")
    rp.add_argument("--db", default="state/replay.db")

    sv = sub.add_parser("serve", help="engine + dashboard in one process (Render)")
    sv.add_argument("--config", required=True)
    sv.add_argument("--mode", default="paper", choices=["paper", "live"])
    sv.add_argument("--port", type=int, default=8080)
    sv.add_argument("--results", default="results")
    sv.add_argument("--force", action="store_true")
    sv.add_argument("-v", "--verbose", action="store_true")

    mu = sub.add_parser("multi", help="every ticker vs QQQ, netted book, streaming prices")
    mu.add_argument("--config", default="config/mu_qqq_daily.toml")
    mu.add_argument("--universe", default="MU,AMD,WDC,STX,NVDA,AMAT,AMKR,MKSI,TER,ASML,LRCX,INTC,MRVL,COHR")
    mu.add_argument("--universe-file")
    mu.add_argument("--feed", default="finnhub", choices=["finnhub", "ibkr", "yfinance", "alphavantage"])
    mu.add_argument("--broker", choices=["paper", "ibkr"])
    mu.add_argument("--mode", default="paper", choices=["paper", "live"])
    mu.add_argument("--gate", type=float, default=0.3)
    mu.add_argument("--poll", type=float, default=2.0)
    mu.add_argument("--db")
    mu.add_argument("-v", "--verbose", action="store_true")

    pp = sub.add_parser("perp", help="continuous stat arb on Hyperliquid perp prices (paper)")
    pp.add_argument("--config", default="config/mu_qqq_daily.toml")
    pp.add_argument("--db", default="state/perp_live.db")
    pp.add_argument("--serve", action="store_true", help="also serve the dashboard on $PORT")
    pp.add_argument("--port", type=int, default=8080)
    pp.add_argument("--tickers")
    pp.add_argument("--rules", help="rules file (default config/live_rules.json, chosen by walk-forward)")
    pp.add_argument("--entry-z", type=float)
    pp.add_argument("--exit-z", type=float)
    pp.add_argument("--confirm-min", type=float)
    pp.add_argument("--sizing", choices=["shares", "shares_scaled", "notional", "beta"],
                    help="default shares: 1 stock : 1 QQQ; shares_scaled: equal share counts with a ~$unit QQQ leg; beta = QQQ leg beta x $unit")
    pp.add_argument("--strategy", choices=["beta_capture", "two_sided", "momentum_long", "anchored_grid"],
                    help="default beta_capture (risk-on/off beta trade); two_sided = z-score stat arb; momentum_long = one-sided z momentum")
    pp.add_argument("--no-bond-filter", action="store_true", help="beta_capture: regime from QQQ trend only")
    pp.add_argument("--no-reverse", action="store_true", help="beta_capture: no risk-off short-stock / long-QQQ side")
    pp.add_argument("--trend", action="store_true", help="QQQ trend filter: long stock only above the 200-day MA, short stock only below")
    pp.add_argument("--unit-shares", type=float)
    pp.add_argument("--hedge-shares", type=float)
    pp.add_argument("--unit", type=float, help="$ per leg when --sizing notional")
    pp.add_argument("--max-open", type=int)
    pp.add_argument("--ml", action="store_true", help="enable the ML meta-filter (needs a validated model)")
    pp.add_argument("--hours", choices=["always", "us"])
    pp.add_argument("-v", "--verbose", action="store_true")

    pr = sub.add_parser("perp-replay", help="replay the live perp engine over historical daily closes (paper)")
    pr.add_argument("--db", default="state/perp_replay.db")
    pr.add_argument("--start", default="2025-01-02")
    pr.add_argument("--end")
    pr.add_argument("--rules")
    pr.add_argument("--sizing", choices=["shares", "shares_scaled", "notional", "beta"])
    pr.add_argument("--strategy", choices=["beta_capture", "two_sided", "momentum_long"],
                    help="beta_capture replays on intraday bars (data/intraday/close_5m.csv.gz)")
    pr.add_argument("--trend", action="store_true")
    pr.add_argument("--unit", type=float)
    pr.add_argument("--unit-shares", type=float)
    pr.add_argument("--hedge-shares", type=float)
    pr.add_argument("-v", "--verbose", action="store_true")

    un = sub.add_parser("universe", help="discover + validate every Hyperliquid equity perp")
    un.add_argument("--min-corr", type=float, default=0.5)
    mt = sub.add_parser("ml-train", help="retrain the ML meta-filter (daily history + live paper trades)")
    mt.add_argument("--db", default="state/perp_live.db")
    mt.add_argument("--models", default="models")
    mt.add_argument("--min-auc", type=float, default=0.53)
    mt.add_argument("-v", "--verbose", action="store_true")

    st = sub.add_parser("status")
    st.add_argument("--db", default="state/spreadgrid.db")

    tk = sub.add_parser("tick", help="low-latency beta_capture on 100T/1000T bars, 1:1 shares (paper only)")
    tk.add_argument("--clock", choices=["100T", "1000T"], default=None, help="active clock (default from config/tick_rules.json)")
    tk.add_argument("--db", default="state/tick_paper.db")
    tk.add_argument("--rules", default="config/tick_rules.json")
    tk.add_argument("--minutes", type=float, default=None, help="stop after N minutes (default: run forever)")
    tk.add_argument("--bond-filter", choices=["on", "off"], default=None, help="override the rules' bond filter")
    tk.add_argument("--risk-on-only", action="store_true", help="disable the risk-off (short stock / long QQQ) side")
    tk.add_argument("--no-rtt", action="store_true")
    tk.add_argument("-v", "--verbose", action="store_true")
    gd = sub.add_parser("grid", help="anchored pair grid (--strategy anchored_grid): backtest one parameter set")
    gd.add_argument("--strategy", default="anchored_grid", choices=["anchored_grid"])
    gd.add_argument("--dataset", default="60m", choices=["1000T_long", "5m", "60m", "daily"])
    gd.add_argument("--anchor", type=float, default=0.0, help="QQQ anchor price (0 = price at start)")
    gd.add_argument("--step", default="1%", help="grid spread: '0.5%%' or '$4'")
    gd.add_argument("--target", default="$4", help="take profit per level: '$4' spread P&L or '1%%' of gross")
    gd.add_argument("--max-levels", type=int, default=4)
    gd.add_argument("--stop", default="0", help="per-pair stop, same units as --target (0 = none)")
    gd.add_argument("--reset-bars", type=int, default=0, help="re-anchor after N bars (0 = only on a max-levels breach)")
    gd.add_argument("--mode", choices=["trend", "revert"], default="trend")
    gd.add_argument("--fill", choices=["maker", "taker"], default="maker")
    gd.add_argument("--through-bp", type=float, default=1.0)
    gd.add_argument("--miss", type=float, default=0.0, help="probability a limit fill is missed")
    gd.add_argument("--select", default="top", help="'top' (best-beta name) or a ticker, e.g. MU")
    gd.add_argument("--sides", type=int, default=0, choices=[-1, 0, 1])
    gd.add_argument("--start", default=None)
    bb = sub.add_parser("betas", help="beta leaderboard vs QQQ: up/down beta, corr, stability, $-beta, capture per 1%%")
    bb.add_argument("--db", default="state/tick_paper.db", help="live tick journal (falls back to proxy bars)")
    bb.add_argument("--top", type=int, default=25)
    bb.add_argument("--json", action="store_true")
    gl = sub.add_parser("grid-live", help="long-running PAPER anchored grid, each ticker its own grid vs QQQ (1:1 shares)")
    gl.add_argument("--db", default="state/grid_paper.db")
    gl.add_argument("--pairs", default=None, help="comma list (default MU,AMD,SNDK,CRWV,DELL,LITE,NVDA,AVGO,WDC,STX)")
    gl.add_argument("-v", "--verbose", action="store_true")
    gs = sub.add_parser("grid-serve", help="Render: grid dashboard on $PORT (auth) + PAPER grid-live engine in one process")
    gs.add_argument("--db", default="state/grid_paper.db")
    gs.add_argument("--pairs", default=None)
    gs.add_argument("--port", type=int, default=8080)
    gs.add_argument("-v", "--verbose", action="store_true")
    sa = sub.add_parser("statarb-live", help="stat-arb v2 PAPER execution engine (own journal; /statarb page)")
    sa.add_argument("--db", default="state/statarb_paper.db")
    sa.add_argument("--no-mirror", action="store_true", help="never mirror to Postgres (box)")
    sa.add_argument("-v", "--verbose", action="store_true")
    rt = sub.add_parser("tick-rtt", help="network round trip to the Hyperliquid API from this host")
    rt.add_argument("-n", type=int, default=30)

    a = p.parse_args(argv)
    if a.cmd in ("scan", "backtest"):
        _setup_logging(False)
        logging.getLogger("spreadgrid.risk").setLevel(logging.ERROR)
        logging.getLogger("spreadgrid.oms").setLevel(logging.ERROR)
    {"scan": cmd_scan, "backtest": cmd_backtest, "status": cmd_status, "dashboard": cmd_dashboard,
     "replay": cmd_replay, "serve": cmd_serve, "multi": cmd_multi, "perp": cmd_perp,
     "universe": cmd_universe, "ml-train": cmd_ml_train, "perp-replay": cmd_perp_replay,
     "tick": cmd_tick, "tick-rtt": cmd_tick_rtt, "grid-serve": cmd_grid_serve, "grid": cmd_grid, "betas": cmd_betas, "grid-live": cmd_grid_live, "statarb-live": cmd_statarb_live,
     "paper": lambda x: cmd_run(x, "paper"), "live": lambda x: cmd_run(x, "live")}[a.cmd](a)


if __name__ == "__main__":
    main()
