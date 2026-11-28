"""Independent pre-trade risk and kill switches.

The risk manager can only *block* or *reduce*; it never creates exposure.
Every rejection is logged with a reason so the audit trail explains it.
"""
from __future__ import annotations

import logging
import os
import time
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from .config import RiskLimits
from .models import Order, OrderType

log = logging.getLogger("spreadgrid.risk")


@dataclass
class RiskVerdict:
    ok: bool
    reason: str = ""


class RiskManager:
    def __init__(self, limits: RiskLimits, clock=time.time):
        self.l = limits
        self.clock = clock
        self.halted: Optional[str] = None          # hard halt (drawdown / manual / reconcile)
        self.day_halted: Optional[date] = None     # daily loss halt
        self.peak_equity = limits.capital
        self.day_start_equity = limits.capital
        self.cur_day: Optional[date] = None
        self._order_times: deque[float] = deque()
        self.blackouts = {date.fromisoformat(d) for d in limits.blackout_dates}

    # ---------------- state updates ----------------
    def on_equity(self, equity: float, ts: datetime) -> None:
        d = ts.date()
        if d != self.cur_day:
            self.cur_day = d
            self.day_start_equity = equity
            if self.day_halted and self.day_halted != d:
                log.warning("daily loss halt cleared for new day %s", d)
                self.day_halted = None
        self.peak_equity = max(self.peak_equity, equity)
        dd = 1 - equity / self.peak_equity if self.peak_equity > 0 else 0
        if dd >= self.l.max_drawdown_pct and not self.halted:
            self.halt(f"max drawdown {dd:.1%} >= {self.l.max_drawdown_pct:.0%}")
        day_loss = 1 - equity / self.day_start_equity if self.day_start_equity > 0 else 0
        if day_loss >= self.l.max_daily_loss_pct and self.day_halted != d:
            self.day_halted = d
            log.error("DAILY LOSS HALT: %.2f%% today", day_loss * 100)

    def halt(self, reason: str) -> None:
        self.halted = reason
        log.critical("TRADING HALTED: %s", reason)

    def reset(self) -> None:
        """Manual reset after a human has reviewed the halt."""
        self.halted = None
        self.day_halted = None

    def is_blackout(self, ts: datetime) -> bool:
        return ts.date() in self.blackouts

    @property
    def can_open(self) -> bool:
        return not self.halted and not self.day_halted and not os.path.exists(self.l.kill_file)

    # ---------------- pre-trade check ----------------
    def check(self, order: Order, last_px: float, positions: dict, prices: dict,
              equity: float, reducing: bool) -> RiskVerdict:
        """reducing=True means the order shrinks |position| (always allowed unless invalid)."""
        if os.path.exists(self.l.kill_file):
            return RiskVerdict(False, f"kill file '{self.l.kill_file}' present")
        if order.qty <= 0:
            return RiskVerdict(False, "non-positive qty")
        if not last_px or last_px <= 0:
            return RiskVerdict(False, "no valid price")
        if order.qty > self.l.max_order_qty:
            return RiskVerdict(False, f"qty {order.qty} > max_order_qty")
        notional = order.qty * last_px
        if notional > self.l.max_order_notional:
            return RiskVerdict(False, f"order ${notional:,.0f} > max_order_notional")
        if order.order_type == OrderType.LIMIT and order.limit_price:
            dev_bps = abs(order.limit_price / last_px - 1) * 1e4
            if dev_bps > self.l.price_collar_bps:
                return RiskVerdict(False, f"limit {dev_bps:.0f}bps from last > collar")
        now = self.clock()
        while self._order_times and now - self._order_times[0] > 60:
            self._order_times.popleft()
        if len(self._order_times) >= self.l.max_orders_per_min:
            return RiskVerdict(False, "order rate limit")
        if reducing:
            self._order_times.append(now)
            return RiskVerdict(True, "reducing")
        if self.halted:
            return RiskVerdict(False, f"halted: {self.halted}")
        if self.day_halted:
            return RiskVerdict(False, "daily loss halt")
        new_pos = positions.get(order.symbol, 0) + order.signed_qty
        if abs(new_pos) * last_px > self.l.max_symbol_notional:
            return RiskVerdict(False, f"{order.symbol} exposure > max_symbol_notional")
        gross = sum(abs(q) * prices.get(s, 0) for s, q in positions.items() if s != order.symbol)
        gross += abs(new_pos) * last_px
        cap = max(equity, 0) * self.l.max_gross_leverage
        if gross > cap:
            return RiskVerdict(False, f"gross ${gross:,.0f} > {self.l.max_gross_leverage}x equity")
        self._order_times.append(now)
        return RiskVerdict(True)
