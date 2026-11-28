"""Live / paper runner.

  1. Pull warm-up history for target, hedges and IEF from the history provider
  2. (optional) Walk-forward eligibility gate on that same live history
  3. Restore state from the SQLite journal, reconcile with the broker
  4. Loop: poll quotes -> stale-data check -> on_tick (order mgmt, leg-hedging)
           -> at each bar boundary during US market hours -> on_bar (strategy)
  5. Ctrl-C / SIGTERM: cancel working orders, persist state, exit cleanly
     (positions are left as-is unless --flatten-on-exit; flattening is a decision)
"""
from __future__ import annotations

import logging
import signal
import time
from datetime import datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

from .brokers.paper import PaperBroker
from .config import EngineConfig
from .engine import Engine
from .feeds.base import INTERVAL_BARS_PER_YEAR, DataError
from .feeds.providers import make_history, make_quotes
from .journal import Journal
from .scanner import walk_forward

log = logging.getLogger("spreadgrid.live")
NY = ZoneInfo("America/New_York")
RTH_OPEN, RTH_CLOSE = dtime(9, 30), dtime(16, 0)
DAILY_DECISION = dtime(15, 50)   # daily bars: decide 10 min before the close


def market_open(now_utc: datetime) -> bool:
    ny = now_utc.astimezone(NY)
    return ny.weekday() < 5 and RTH_OPEN <= ny.time() < RTH_CLOSE


def bar_key(now_utc: datetime, interval: str):
    """Identifier of the bar that `now` belongs to; a change = previous bar closed."""
    ny = now_utc.astimezone(NY)
    if interval == "1d":
        return ny.date() if ny.time() >= DAILY_DECISION else None
    if interval == "1wk":
        return ny.isocalendar()[:2] if ny.weekday() == 4 and ny.time() >= DAILY_DECISION else None
    mins = int(interval.rstrip("m"))
    m = (ny.hour * 60 + ny.minute) - (9 * 60 + 30)
    return (ny.date(), m // mins) if m >= 0 else None


def make_broker(cfg: EngineConfig):
    if cfg.broker == "ibkr":
        from .brokers.ibkr import IBKRBroker
        return IBKRBroker()
    return PaperBroker(cfg.costs, fill_on_submit=True, partial_fill_prob=0.1)


def run_live(cfg: EngineConfig, force: bool = False, flatten_on_exit: bool = False,
             max_loops: int | None = None) -> None:
    cfg.costs.bars_per_year = INTERVAL_BARS_PER_YEAR.get(cfg.data.interval, 252)
    syms = list(dict.fromkeys([cfg.target, cfg.hedge, *cfg.extra_hedges] + ([cfg.bond] if cfg.bond else [])))
    hist = make_history(cfg.data.history, cfg.data.csv_dir)
    qp = make_quotes(cfg.data.quotes)

    log.info("fetching %d bars of %s history for %s from %s", cfg.data.history_bars,
             cfg.data.interval, syms, hist.name)
    px = hist.history_many(syms, cfg.data.interval, cfg.data.history_bars)
    need = cfg.spread.lookback + (cfg.spread.zwin or cfg.spread.lookback) + 2
    if px.dropna(subset=[cfg.target, cfg.hedge]).shape[0] < need:
        raise DataError(f"only {len(px)} bars of history; strategy needs {need}")

    if cfg.strategy == "spread_grid":
        wf = walk_forward(cfg, px)
        log.info("walk-forward on live history: %s", {k: round(v, 3) if isinstance(v, float) else v
                                                     for k, v in wf.items()})
        eligible = "error" not in wf and wf["is_sharpe"] >= 0 and wf["oos_sharpe"] >= 0.3
        if not eligible:
            msg = f"{cfg.target}/{cfg.hedge} ({cfg.spread.mode}) FAILED the walk-forward gate"
            if cfg.mode == "live" and not force:
                raise SystemExit(msg + " — refusing to trade live. Use paper mode, re-scan, or --force.")
            log.warning(msg + " — continuing because mode=%s force=%s", cfg.mode, force)

    broker = make_broker(cfg)
    broker.connect()
    journal = Journal(cfg.db_path)
    eng = Engine(cfg, broker, journal=journal, record=False)
    eng.warmup(px)
    eng.restore_book()
    if not eng.reconcile():
        log.critical("reconciliation failed: %s — new exposure blocked until reset", eng.risk.halted)

    stop = {"flag": False}

    def _sig(*_):
        stop["flag"] = True
    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    last_key, last_quote_ts, loops = None, {}, 0
    last_reconcile = time.time()
    log.info("engine running: %s vs %s, mode=%s broker=%s interval=%s", cfg.target, cfg.hedge,
             cfg.mode, cfg.broker, cfg.data.interval)
    while not stop["flag"]:
        loops += 1
        if max_loops and loops > max_loops:
            break
        now = datetime.now(timezone.utc)
        try:
            q = qp.quotes(syms)
        except Exception as e:
            log.error("quote fetch failed: %s", e)
            q = {}
        prices = {s: p for s, (p, _) in q.items()}
        for s, (_, ts) in q.items():
            last_quote_ts[s] = now
        stale = [s for s in [cfg.target, cfg.hedge] if
                 (now - last_quote_ts.get(s, datetime.min.replace(tzinfo=timezone.utc))).total_seconds()
                 > cfg.risk.stale_data_seconds]
        if market_open(now):
            if stale:
                log.warning("stale data for %s — no new orders", stale)
                eng.oms.cancel_all()
            else:
                eng.on_tick(now, prices)
                eng.save_book()
                k = bar_key(now, cfg.data.interval)
                if k is not None and k != last_key:
                    if last_key is not None or cfg.data.interval in ("1d", "1wk"):
                        d = eng.on_bar(now, {**eng.last_prices, **prices})
                        if d:
                            log.info("BAR %s %s | z=%.2f beta=%.2f regime=%s | pos %s",
                                     k, d.reason, d.diagnostics.get("z", float("nan")),
                                     d.diagnostics.get("beta", float("nan")),
                                     d.diagnostics.get("regime"), eng.pf.qtys())
                    last_key = k
        if journal.get("reset_request"):
            log.warning("halt reset requested from dashboard")
            eng.risk.reset()
            journal.put("reset_request", False)
        if time.time() - last_reconcile > 300:
            eng.reconcile()
            last_reconcile = time.time()
        broker.poll()
        time.sleep(cfg.data.poll_seconds)

    log.info("shutting down: cancelling working orders")
    eng.oms.cancel_all()
    if flatten_on_exit and eng.last_prices:
        eng.desired = {s: 0 for s in eng.traded}
        eng.oms.rebalance(eng.desired, eng.last_prices, datetime.now(timezone.utc),
                          lead=cfg.target, basket=True, signature="flatten-on-exit")
    eng.save_book()
    broker.close()
