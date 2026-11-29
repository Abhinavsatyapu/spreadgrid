"""Continuous live stat arb on Hyperliquid perp prices: any ticker vs QQQ (hedged with XYZ100).

Rules (per ticker, evaluated on EVERY price update, 24/7 unless trade_hours="us"):
  beta & z      regression of the stock on QQQ over the last 252 daily closes; today's live
                perp price is the current point (stock-equivalent, see feeds/hyperliquid.py)
  ENTRY         z >= +entry for `confirm_s` seconds in a row, ticker passes the gate, beta 0.3-5
                -> BUY $unit of the stock perp and SHORT $unit of the QQQ hedge, together
  EXIT          z <= +exit for `confirm_s` seconds in a row (and held >= min_hold_s)
                -> close both legs
  never the reverse trade; one netted hedge for all open pairs; paper fills at the live mid
  +/- slippage; every closed trade is logged with entry, exit and P&L.

The daily rules were backtested on closes; evaluating them continuously with a confirmation
window is NOT the backtested timing. Paper-trade first.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import pandas as pd

from .approval import make_approval
from .brokers.base import Broker
from .brokers.paper import PaperBroker
from .config import EngineConfig
from .journal import Journal
from .models import Position
from .oms import OrderManager
from .portfolio import Portfolio
from .risk import RiskManager
from .signals import RollingSpread, fast_snapshot, fast_z

log = logging.getLogger("spreadgrid.perp")
NY = ZoneInfo("America/New_York")


@dataclass
class Pair:
    ticker: str
    status: str = "flat"            # flat | entry_pending | open | exit_pending
    since: float = 0.0              # when the pending condition started (epoch s)
    opened: float = 0.0
    q_t: int = 0
    q_h: int = 0
    entry_t: float = 0.0
    entry_h: float = 0.0
    z_open: float = 0.0


@dataclass
class PerpParams:
    entry_z: float = 1.0
    exit_z: float = 0.5
    confirm_s: float = 600.0        # condition must hold this long (filters tick noise)
    min_hold_s: float = 3600.0
    unit: float = 10_000.0          # $ per leg
    trade_hours: str = "always"     # "always" (perps trade 24/7) | "us" (09:30-16:00 ET weekdays)
    beta_min: float = 0.3
    beta_max: float = 5.0
    slippage_bps: float = 5.0
    fee_bps: float = 4.5            # Hyperliquid taker fee per side (approx.)


def us_hours(now: datetime) -> bool:
    ny = now.astimezone(NY)
    return ny.weekday() < 5 and dtime(9, 30) <= ny.time() < dtime(16, 0)


class PerpLiveEngine:
    def __init__(self, base: EngineConfig, tickers: list[str], history: pd.DataFrame, broker: Broker,
                 journal: Journal, allowed: set, params: PerpParams = PerpParams()):
        self.cfg, self.p = base, params
        self.hedge = base.hedge
        self.tickers = [t for t in tickers if t in history and t != self.hedge]
        self.broker, self.j = broker, journal
        self.allowed = set(allowed)
        self.risk = RiskManager(base.risk, clock=time.time)
        self.pf = Portfolio(base.risk.capital, base.costs.borrow_rate_annual, 252 * 24 * 60)
        self.oms = OrderManager(broker, self.risk, self.pf, journal, base.execution, make_approval("auto"),
                                use_market_orders=isinstance(broker, PaperBroker))
        self.models = {t: RollingSpread(base.spread.lookback, 1) for t in self.tickers}
        self.pairs = {t: Pair(t) for t in self.tickers}
        self.trades: list[dict] = []
        self.live: dict = {}
        self.last_mark = 0.0
        self.rolled_on = None
        warm = base.spread.lookback + (base.spread.zwin or base.spread.lookback) + 40
        h = history[[self.hedge] + self.tickers].dropna(subset=[self.hedge]).tail(warm)   # only what the signal needs
        for _, row in h.iterrows():
            for t in self.tickers:
                v = row[t]
                if v == v and v > 0:
                    self.models[t].update(float(v), [float(row[self.hedge])])
        self.history_end = h.index[-1]
        self.snaps = {t: fast_snapshot(self.models[t]) for t in self.tickers}
        self._restore()

    # ---------------------------------------------------------------- state
    def _restore(self):
        st = self.j.get("perp_state") or {}
        for t, d in (st.get("pairs") or {}).items():
            if t in self.pairs:
                self.pairs[t] = Pair(**d)
        self.trades = st.get("trades", [])
        for s, (q, a) in (self.j.get("book") or {}).items():
            self.pf.positions[s] = Position(s, int(q), float(a))
        if isinstance(self.broker, PaperBroker) and not self.broker.positions():
            self.broker._pos = {s: p.qty for s, p in self.pf.positions.items() if p.qty}
        self.pf.capital = st.get("capital", self.pf.capital)
        if self.pf.positions:
            log.info("restored book %s and %d trades", self.pf.qtys(), len(self.trades))

    def _save(self):
        self.j.put("perp_state", {"pairs": {t: vars(p) for t, p in self.pairs.items()},
                                  "trades": self.trades[-1000:], "capital": self.pf.capital})
        self.j.put("book", {s: [p.qty, p.avg_price] for s, p in self.pf.positions.items() if p.qty})

    # ---------------------------------------------------------------- helpers
    def _desired(self, prices) -> dict:
        want = {t: self.pairs[t].q_t for t in self.tickers}
        want[self.hedge] = sum(p.q_h for p in self.pairs.values())
        return want

    def _cost(self, notional: float) -> float:
        return abs(notional) * (self.p.slippage_bps + self.p.fee_bps) / 1e4

    def _open(self, t, now, prices, z):
        pt, ph = prices[t], prices[self.hedge]
        q_t = int(round(self.p.unit / pt))
        q_h = -int(round(self.p.unit / ph))
        if q_t <= 0 or q_h >= 0:
            return
        pr = self.pairs[t]
        pr.status, pr.opened, pr.q_t, pr.q_h = "open", now, q_t, q_h
        pr.entry_t, pr.entry_h, pr.z_open = pt, ph, z
        log.info("OPEN %s: BUY %d %s @ %.2f, SHORT %d %s @ %.2f (z %.2f)", t, q_t, t, pt, -q_h, self.hedge, ph, z)

    def _close(self, t, now, prices, z, why):
        pr = self.pairs[t]
        pt, ph = prices[t], prices[self.hedge]
        gross = pr.q_t * (pt - pr.entry_t) + pr.q_h * (ph - pr.entry_h)
        costs = self._cost(pr.q_t * pr.entry_t) + self._cost(pr.q_h * pr.entry_h) \
            + self._cost(pr.q_t * pt) + self._cost(pr.q_h * ph)
        self.trades.append({"ticker": t, "opened": datetime.fromtimestamp(pr.opened, timezone.utc).isoformat(),
                            "closed": now.isoformat(), "q_t": pr.q_t, "entry_t": pr.entry_t, "exit_t": pt,
                            "q_h": pr.q_h, "entry_h": pr.entry_h, "exit_h": ph, "z_open": pr.z_open,
                            "z_close": z, "gross": gross, "costs": costs, "pnl": gross - costs, "why": why})
        log.info("CLOSE %s (%s): P&L %+.2f", t, why, gross - costs)
        self.pairs[t] = Pair(t)

    def open_pnl(self, prices) -> dict:
        out = {}
        for t, pr in self.pairs.items():
            if pr.q_t and t in prices and self.hedge in prices:
                g = pr.q_t * (prices[t] - pr.entry_t) + pr.q_h * (prices[self.hedge] - pr.entry_h)
                out[t] = g - self._cost(pr.q_t * pr.entry_t) - self._cost(pr.q_h * pr.entry_h)
        return out

    # ---------------------------------------------------------------- main
    def roll_day(self, now: datetime, prices: dict):
        """After the US close: today's prices become the newest daily bar in the history."""
        for t in self.tickers:
            if prices.get(t) and prices.get(self.hedge):
                self.models[t].update(prices[t], [prices[self.hedge]])
        self.snaps = {t: fast_snapshot(self.models[t]) for t in self.tickers}
        self.rolled_on = now.astimezone(NY).date()
        log.info("daily bar committed for %s", self.rolled_on)

    def tick(self, now: datetime, prices: dict, ages: Optional[dict] = None):
        if isinstance(self.broker, PaperBroker):
            self.broker.update_market(prices, now)
        ny = now.astimezone(NY)
        if ny.weekday() < 5 and ny.time() >= dtime(16, 1) and self.rolled_on != ny.date() \
                and pd.Timestamp(ny.date()) > self.history_end:
            self.roll_day(now, prices)
        eq = self.pf.equity(prices) if prices else self.pf.capital
        self.risk.on_equity(eq, now)
        ts = now.timestamp()
        can_trade = self.p.trade_hours == "always" or us_hours(now)
        hp = prices.get(self.hedge)
        board = {}
        for t in self.tickers:
            pr = self.pairs[t]
            px = prices.get(t)
            if not px or not hp:
                board[t] = {"status": pr.status, "z": None}
                continue
            sn = self.snaps.get(t)
            if sn is None:
                board[t] = {"status": pr.status, "z": None, "px": px, "allowed": t in self.allowed}
                continue
            z, beta = fast_z(sn, px, [hp]), sn["beta"]
            ok_beta = self.p.beta_min <= abs(beta) <= self.p.beta_max if beta == beta else False
            if self.risk.halted and pr.status in ("open", "exit_pending"):
                self._close(t, now, prices, z, f"halt: {self.risk.halted}")
            elif pr.status in ("flat", "entry_pending"):
                cond = (z >= self.p.entry_z and t in self.allowed and ok_beta and can_trade
                        and self.risk.can_open)
                if not cond:
                    pr.status, pr.since = "flat", 0.0
                elif pr.status == "flat":
                    pr.status, pr.since = "entry_pending", ts
                elif ts - pr.since >= self.p.confirm_s:
                    self._open(t, ts, prices, z)
            else:
                cond = z <= self.p.exit_z and can_trade and ts - pr.opened >= self.p.min_hold_s
                if not cond:
                    pr.status, pr.since = "open", 0.0
                elif pr.status == "open":
                    pr.status, pr.since = "exit_pending", ts
                elif ts - pr.since >= self.p.confirm_s:
                    self._close(t, now, prices, z, "z fell to exit line")
            pr = self.pairs[t]
            board[t] = {"z": z, "beta": beta, "px": px, "status": pr.status, "allowed": t in self.allowed,
                        "pending_s": (ts - pr.since) if pr.status.endswith("pending") else None,
                        "age_s": (ages or {}).get(t)}
        want = self._desired(prices)
        if any(want.get(s, 0) != self.pf.qty(s) for s in want):
            self.oms.rebalance(want, prices, now, lead=None, basket=True, signature="perp-live")
        opnl = self.open_pnl(prices)
        realized = sum(x["pnl"] for x in self.trades)
        self.live = {"ts": now.isoformat(), "board": board, "prices": prices, "open_pnl": opnl,
                     "realized": realized, "unrealized": sum(opnl.values()), "equity_book": eq,
                     "equity": self.pf.capital + realized + sum(opnl.values()),
                     "can_trade": can_trade, "halted": self.risk.halted, "allowed": sorted(self.allowed),
                     "pairs": {t: vars(p) for t, p in self.pairs.items() if p.status != "flat"},
                     "trades": self.trades[-200:], "params": vars(self.p), "hedge": self.hedge,
                     "capital": self.pf.capital}
        self.j.put("perp_live", self.live)
        if ts - self.last_mark >= 60:
            self.j.mark(now.isoformat(), self.live["equity"], self.pf.gross(prices), self.pf.net(prices))
            self.last_mark = ts
        self._save()
