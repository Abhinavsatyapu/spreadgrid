"""Run the continuous perp stat arb (+ optional dashboard) — the process Render keeps alive.

    python -m spreadgrid perp --serve          # engine + dashboard on $PORT (password: DASH_PASSWORD)
"""
from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from .brokers.paper import PaperBroker
from .config import load_config
from .feeds.hyperliquid import DEFAULT_MAP, HyperliquidStream
from .journal import Journal
from .live_multi import ticker_pnl
from .multi import rolling_gate
from .perp_live import PerpLiveEngine, PerpParams

log = logging.getLogger("spreadgrid.perp_run")
NY = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parents[1]


def run(config="config/mu_qqq_daily.toml", db="state/perp_live.db", serve=False, port=8080,
        tickers=None, params: PerpParams | None = None, max_loops=None, stream=None, history=None):
    cfg = load_config(ROOT / config if not Path(config).is_absolute() else config, mode="paper")
    cfg.risk.max_symbol_notional = max(cfg.risk.max_symbol_notional, 100_000)
    cfg.risk.max_order_notional = max(cfg.risk.max_order_notional, 60_000)
    cfg.risk.max_gross_leverage = max(cfg.risk.max_gross_leverage, 3.0)
    px = history if history is not None else pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True)
    tickers = tickers or [t for t in DEFAULT_MAP if t not in ("QQQ", "SMH") and t in px]
    dbp = str(ROOT / db) if not Path(db).is_absolute() else db
    j = Journal(dbp)
    if serve:                                   # bind the port first: hosts kill apps that start slowly
        from .dashboard.server import serve as dserve
        srv = dserve([dbp], int(os.environ.get("PORT", port)), str(ROOT / "results"),
                     "0.0.0.0" if os.environ.get("DASH_PASSWORD") else "127.0.0.1")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    gate_file = ROOT / "results/perp_gate.json"
    g = json.load(open(gate_file)) if gate_file.exists() else {}
    if g and set(g.get("tickers", [])) >= set(tickers):
        allowed, sharpe = set(g["allowed"]), g["trailing_sharpe"]
        log.info("gate from %s (as of %s): %s", gate_file.name, g.get("asof"), sorted(allowed))
    else:
        log.info("history to %s; computing the gate for %d perp tickers", px.index[-1].date(), len(tickers))
        pnl = ticker_pnl(cfg, px.loc["2001":], tickers)
        allowed = rolling_gate(pnl, pd.Timestamp(datetime.now(NY).date()))
        sharpe = {t: float(pnl[t].mean() / pnl[t].std() * 252 ** .5) for t in pnl if pnl[t].std() > 0}
    log.info("gate allows: %s", sorted(allowed))
    j.put("gate", {"allowed": sorted(allowed), "trailing_sharpe": sharpe})
    j.put("perp_live", {"ts": datetime.now(timezone.utc).isoformat(), "board": {}, "params": vars(params or PerpParams()),
                        "hedge": cfg.hedge, "trades": [], "capital": cfg.risk.capital, "starting": True})
    stream = stream or HyperliquidStream(tickers + [cfg.hedge])
    last = px.index[-1]
    close_ms = int(datetime(last.year, last.month, last.day, 16, 0, tzinfo=NY).timestamp() * 1000)
    if hasattr(stream, "calibrate"):
        f = stream.calibrate({t: float(px[t].iloc[-1]) for t in tickers + [cfg.hedge] if px[t].iloc[-1] == px[t].iloc[-1]}, close_ms)
        j.put("calibration", {"asof": str(last.date()), "factors": f})
    broker = PaperBroker(cfg.costs, fill_on_submit=True)
    eng = PerpLiveEngine(cfg, tickers, px, broker, j, allowed, params or PerpParams())
    stop = {"f": False}
    try:
        signal.signal(signal.SIGTERM, lambda *a: stop.update(f=True))
        signal.signal(signal.SIGINT, lambda *a: stop.update(f=True))
    except ValueError:
        pass                                   # not in main thread (tests)
    loops = 0
    while not stop["f"]:
        loops += 1
        if max_loops and loops > max_loops:
            break
        now = datetime.now(timezone.utc)
        q = stream.quotes(tickers + [cfg.hedge])
        prices = {s: p for s, (p, _) in q.items()}
        ages = {s: (now - ts).total_seconds() for s, (_, ts) in q.items()}
        if prices.get(cfg.hedge):
            try:
                eng.tick(now, prices, ages)
            except Exception:
                log.exception("tick failed")
        if loops % 300 == 1:
            lv = eng.live or {}
            zs = {t: round(b["z"], 2) for t, b in (lv.get("board") or {}).items() if b.get("z") is not None}
            log.info("heartbeat: %d prices via %s, equity %.2f, open %s, trades %d, z %s", len(prices),
                     getattr(stream, "mode", "?"), lv.get("equity", 0), list((lv.get("pairs") or {}).keys()),
                     len(lv.get("trades") or []), dict(sorted(zs.items(), key=lambda x: -x[1])[:5]))
        if j.get("reset_request"):
            eng.risk.reset()
            j.put("reset_request", False)
        time.sleep(1.0)
    stream.close()
    return eng
