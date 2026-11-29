"""Replay the LIVE perp engine (same code path as `perp`) over historical daily closes.

    python -m spreadgrid replay --start 2025-01-02 --db state/perp_replay.db

Each trading day the engine gets two ticks: 15:59 New York (signal on that day's close, against
the fit through yesterday), then 16:02 (the daily bar is committed and every ticker re-fitted).
A condition seen at 15:59 on day t is confirmed and filled at 15:59 on day t+1, i.e. at the next
close, the same timing as the vectorized backtest. Funding uses constant annual rates (perp
longs pay ~6.5%/yr, the QQQ short earns ~3%/yr). The result is an ordinary journal: open it
with the dashboard (`python -m spreadgrid dashboard --db state/perp_replay.db`). Paper only.
"""
from __future__ import annotations

import logging
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

import pandas as pd

from .brokers.paper import PaperBroker
from .config import load_config
from .feeds.hyperliquid import DEFAULT_MAP
from .journal import Journal
from .perp_gate import compute_gate
from .perp_live import PerpLiveEngine, PerpParams

log = logging.getLogger("spreadgrid.replay")
NY = ZoneInfo("America/New_York")


def replay(db: str, start: str = "2025-01-02", end: str | None = None, params: PerpParams | None = None,
           closes: str = "data/universe/close_1d.csv", config: str = "config/mu_qqq_daily.toml",
           tickers: list[str] | None = None, fund_long: float = 0.065, fund_short: float = 0.03) -> PerpLiveEngine:
    px = pd.read_csv(closes, index_col=0, parse_dates=True).sort_index()
    cfg = load_config(config, mode="paper")
    cfg.risk.max_orders_per_min = 10_000            # wall-clock throttle is meaningless in a replay
    cfg.risk.max_symbol_notional = max(cfg.risk.max_symbol_notional, 1e6)
    hedge = cfg.hedge
    tick = [t for t in (tickers or DEFAULT_MAP) if t in px and t != hedge and t != "SMH"]
    hist = px.loc[:pd.Timestamp(start) - pd.Timedelta(days=1)]
    days = px.loc[start:end].index
    gate = compute_gate(hist, tick, cfg, asof=hist.index[-1])
    allowed = set(gate["allowed"])
    rates = {t: fund_long / 8760 for t in tick}
    rates[hedge] = fund_short / 8760                 # positive rate: the short hedge receives
    p = params or PerpParams()
    eng = PerpLiveEngine(cfg, tick, hist, PaperBroker(cfg.costs, fill_on_submit=True), Journal(db), allowed, p,
                         funding_src=lambda: rates)
    eng.j.put("gate", gate)
    eng.j.put("replay", {"start": str(days[0].date()), "end": str(days[-1].date()), "closes": closes,
                         "gate_asof": str(hist.index[-1].date()), "note": "live engine replayed on daily closes"})
    clock = {"ts": 0.0}
    eng.risk.clock = lambda: clock["ts"]
    for d in days:
        row = px.loc[d]
        prices = {c: float(row[c]) for c in [hedge] + eng.tickers if c in row and row[c] == row[c]}
        if hedge not in prices:
            continue
        for hm in (dtime(15, 59), dtime(16, 2)):
            now = datetime.combine(d.date(), hm, tzinfo=NY)
            clock["ts"] = now.timestamp()
            eng.tick(now, prices)
    eng._save(force=True)
    log.info("replay %s..%s: %d trades, %d open, equity %.2f", days[0].date(), days[-1].date(),
             len(eng.trades), eng.n_open(), eng.live.get("equity", 0))
    return eng
