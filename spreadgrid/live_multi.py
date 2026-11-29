"""Live / paper runner for the multi-ticker stat arb with streaming prices.

    export FINNHUB_API_KEY=...            # free key, real-time trades, <= 50 symbols
    python -m spreadgrid multi --universe MU,AMD,WDC,STX,NVDA,AMAT --feed finnhub
    python -m spreadgrid multi --universe-file config/universe.txt --feed ibkr --broker ibkr

Start-up: daily history (yfinance) -> per-ticker backtest of the rules -> rolling gate picks which
tickers may open trades -> signals warmed up -> journal state restored -> stream connected.
Loop (every `poll` seconds): stream prices -> provisional z for every ticker (dashboard) ->
at 15:50 ET once per trading day: the daily decision with live prices -> orders (netted QQQ hedge).
"""
from __future__ import annotations

import copy
import logging
import signal
import time
from datetime import datetime, time as dtime, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from .backtest import run_backtest
from .config import EngineConfig
from .feeds.providers import make_history
from .feeds.stream import make_stream
from .journal import Journal
from .live import make_broker, market_open
from .multi import MultiEngine, rolling_gate

log = logging.getLogger("spreadgrid.live_multi")
NY = ZoneInfo("America/New_York")
DECIDE_AT = dtime(15, 50)


def ticker_pnl(base: EngineConfig, px: pd.DataFrame, tickers: list[str]) -> pd.DataFrame:
    out = {}
    for t in tickers:
        d = px[[t, base.hedge] + ([base.bond] if base.bond in px else [])].dropna(subset=[t, base.hedge])
        if len(d) < base.spread.lookback * 2 + 60:
            continue
        c = copy.deepcopy(base)
        c.target, c.mode = t, "backtest"
        c.costs.bars_per_year = 252 if c.data.interval == "1d" else c.costs.bars_per_year
        c.risk.max_drawdown_pct, c.risk.max_daily_loss_pct = 1.0, 0.99
        c.risk.max_symbol_notional = c.risk.max_order_notional = 10**7
        c.risk.max_gross_leverage, c.risk.max_orders_per_min = 100, 10**6
        out[t] = run_backtest(c, d)["history"]["equity"].diff()
    return pd.DataFrame(out)


def run_multi(base: EngineConfig, universe: list[str], feed: str = "finnhub", gate: float = 0.3,
              poll: float = 2.0, max_loops: int | None = None, history=None, stream=None) -> MultiEngine:
    syms = list(dict.fromkeys(universe + [base.hedge] + ([base.bond] if base.bond else [])))
    hist = history or make_history(base.data.history, base.data.csv_dir)
    px = hist.history_many(syms, "1d", 10**6)
    today = datetime.now(NY).date()
    px = px[px.index.date < today]                      # drop today's partial daily bar
    log.info("history %s -> %s, %d symbols", px.index[0].date(), px.index[-1].date(), px.shape[1])
    pnl = ticker_pnl(base, px, universe)
    allowed = rolling_gate(pnl, pd.Timestamp(today), gate)
    log.info("gate (trailing Sharpe >= %.2f): %d of %d tickers allowed: %s", gate, len(allowed), len(universe), sorted(allowed))
    broker = make_broker(base)
    broker.connect()
    j = Journal(base.db_path)
    eng = MultiEngine(base, universe, broker, j, allowed, record=False)
    eng.warmup(px)
    eng.restore()
    eng.reconcile()
    j.put("gate", {"asof": str(today), "gate": gate, "allowed": sorted(allowed),
                   "trailing_sharpe": {t: float(pnl[t].mean() / pnl[t].std() * 252 ** .5) for t in pnl if pnl[t].std() > 0}})
    stream = stream or make_stream(feed, syms)
    stop = {"f": False}
    signal.signal(signal.SIGINT, lambda *a: stop.update(f=True))
    signal.signal(signal.SIGTERM, lambda *a: stop.update(f=True))
    decided_on = None
    loops = 0
    while not stop["f"]:
        loops += 1
        if max_loops and loops > max_loops:
            break
        now = datetime.now(timezone.utc)
        q = stream.quotes(syms)
        prices = {s: p for s, (p, _) in q.items()}
        age = {s: (now - ts).total_seconds() for s, (_, ts) in q.items()}
        live = eng.provisional(prices)
        j.put("live", {"ts": now.isoformat(), "prices": prices, "age_s": age, "z": live,
                       "feed": getattr(stream, "name", feed), "market_open": market_open(now)})
        ny = now.astimezone(NY)
        if market_open(now) and ny.time() >= DECIDE_AT and decided_on != ny.date():
            stale = [s for s in [base.hedge] + sorted(eng.allowed | {t for t in eng.tickers if eng.pf.qty(t)})
                     if age.get(s, 1e9) > base.risk.stale_data_seconds]
            if stale:
                log.warning("stale prices for %s — postponing the daily decision", stale)
            else:
                eng.on_bar(now, prices)
                decided_on = ny.date()
                log.info("DAILY DECISION %s | book %s", ny.date(), eng.pf.qtys())
        elif eng.oms.working:
            eng.oms.manage_timeouts(now, prices)
        if j.get("reset_request"):
            eng.risk.reset()
            j.put("reset_request", False)
        broker.poll()
        time.sleep(poll)
    eng.oms.cancel_all()
    eng.save()
    stream.close()
    broker.close()
    return eng
