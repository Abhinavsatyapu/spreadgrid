"""Order manager: turns target positions into orders, safely.

Responsibilities
  * diff desired vs actual positions, split orders that cross zero into a
    reducing part and an opening part (so exits are never blocked by risk)
  * legged execution: trade the lead (less liquid) leg first, then hedge the
    quantity that ACTUALLY filled — the hedge is re-derived from real
    positions every cycle, so partial fills and rejects self-heal
  * marketable-limit pricing, timeouts, cancel/replace with widening, and
    escalation to market after N hedge attempts (leg risk must not linger)
  * pre-trade risk + approval gate on new exposure only
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable, Optional

from .brokers.base import Broker
from .config import ExecutionParams
from .journal import Journal
from .models import Fill, Order, OrderStatus, OrderType, Side, new_client_id
from .portfolio import Portfolio
from .risk import RiskManager

log = logging.getLogger("spreadgrid.oms")


class OrderManager:
    def __init__(self, broker: Broker, risk: RiskManager, portfolio: Portfolio,
                 journal: Journal, ex: ExecutionParams, approval: Callable[[str], bool],
                 use_market_orders: bool = False):
        self.b, self.risk, self.pf, self.j, self.ex = broker, risk, portfolio, journal, ex
        self.approval = approval
        self.use_market = use_market_orders
        self.working: dict[str, Order] = {}
        self.hedge_attempts: dict[str, int] = {}
        self.rejects: list[tuple] = []
        self.declined_signature: Optional[str] = None
        self.ts: Optional[datetime] = None
        broker.on_fill = self._on_fill
        broker.on_order = self._on_order

    # ---------------- broker callbacks ----------------
    def _on_fill(self, f: Fill) -> None:
        self.pf.on_fill(f)
        self.j.fill(f)

    def _on_order(self, o: Order) -> None:
        self.j.order(o, self.ts)
        if o.status == OrderStatus.FILLED:
            self.hedge_attempts.pop(o.symbol, None)
        if o.status.is_terminal:
            self.working.pop(o.client_id, None)
        else:
            self.working[o.client_id] = o

    # ---------------- helpers ----------------
    def working_qty(self, sym: str) -> int:
        return sum(o.side.sign * o.remaining for o in self.working.values() if o.symbol == sym)

    def has_working(self, sym: str) -> bool:
        return any(o.symbol == sym for o in self.working.values())

    def _limit(self, side: Side, px: float, sym: str) -> float:
        bps = self.ex.limit_offset_bps + self.hedge_attempts.get(sym, 0) * self.ex.hedge_widen_bps
        return round(px * (1 + side.sign * bps / 1e4), 2)

    def _send(self, sym: str, qty_signed: int, px: float, prices: dict, tag: str,
              reducing: bool, parent: str) -> bool:
        side = Side.BUY if qty_signed > 0 else Side.SELL
        escalate = self.hedge_attempts.get(sym, 0) >= self.ex.hedge_retry
        mkt = self.use_market or escalate
        o = Order(sym, side, abs(qty_signed),
                  OrderType.MARKET if mkt else OrderType.LIMIT,
                  None if mkt else self._limit(side, px, sym),
                  client_id=new_client_id(), parent_id=parent, tag=tag)
        v = self.risk.check(o, px, self.pf.qtys(), prices, self.pf.equity(prices), reducing)
        if not v.ok:
            o.status, o.reject_reason = OrderStatus.REJECTED, f"risk: {v.reason}"
            self.j.order(o, self.ts)
            self.rejects.append((self.ts, sym, qty_signed, v.reason))
            log.warning("RISK REJECT %s %+d: %s", sym, qty_signed, v.reason)
            return False
        self.b.submit(o)
        return True

    def _orders_for_delta(self, sym: str, cur: int, delta: int):
        """Split a delta into (reducing_qty, opening_qty), both signed."""
        if delta == 0:
            return 0, 0
        if cur == 0 or (cur > 0) == (delta > 0):
            return 0, delta
        red = -cur if abs(delta) >= abs(cur) else delta
        return red, delta - red

    # ---------------- main entry ----------------
    def rebalance(self, desired: dict[str, int], prices: dict, ts: datetime,
                  lead: Optional[str], basket: bool, signature: str = "") -> None:
        self.ts = ts
        self.manage_timeouts(ts, prices)
        syms = list(desired)
        if not basket and lead in desired:
            syms = [lead] + [s for s in syms if s != lead]

        plan = []
        for s in syms:
            cur = self.pf.qty(s) + self.working_qty(s)
            delta = desired[s] - cur
            if abs(delta) < self.ex.min_rebalance_shares or self.has_working(s):
                continue
            cur_pos = self.pf.qty(s)
            if (self.ex.rebalance_band_pct and cur_pos and desired[s] and (cur_pos > 0) == (desired[s] > 0)
                    and abs(delta) < self.ex.rebalance_band_pct * abs(cur_pos)):
                continue   # inside the no-trade band: resizing would cost more than it fixes
            red, opn = self._orders_for_delta(s, self.pf.qty(s), delta)
            plan.append((s, red, opn))

        opening = [(s, o) for s, _, o in plan if o]
        if opening:
            if signature and signature == self.declined_signature:
                opening = []
            else:
                summary = f"{signature} | " + ", ".join(f"{s} {o:+d}" for s, o in opening)
                if not self.approval(summary):
                    log.info("approval declined: %s", summary)
                    self.declined_signature = signature
                    opening = []
                else:
                    self.declined_signature = None
        open_ok = {s for s, _ in opening}

        parent = new_client_id("PAIR")
        for i, (s, red, opn) in enumerate(plan):
            px = prices.get(s)
            if not px:
                continue
            if red:
                # exits are sliced to respect fat-finger limits instead of being blocked by them
                lim = self.risk.l
                max_q = max(1, min(lim.max_order_qty, int(lim.max_order_notional / px)))
                left = red
                while left:
                    q = max(-max_q, min(max_q, left))
                    if not self._send(s, q, px, prices, "reduce", True, parent):
                        break
                    left -= q
            if opn and s in open_ok:
                self._send(s, opn, px, prices, "open", False, parent)
            if not basket and s == lead and (red or opn):
                break   # legged: wait for lead fill; hedge is sized next cycle from actual fill

    def manage_timeouts(self, ts: datetime, prices: dict) -> None:
        """Cancel stale working orders; next cycle re-sends at a fresher/wider price."""
        for o in list(self.working.values()):
            if o.created_ts is None or ts is None:
                continue
            age = (ts - o.created_ts).total_seconds()
            if age >= self.ex.leg_timeout_s:
                self.b.cancel(o.client_id)
                self.hedge_attempts[o.symbol] = self.hedge_attempts.get(o.symbol, 0) + 1
                log.info("timeout cancel %s (attempt %d)", o.client_id, self.hedge_attempts[o.symbol])

    def cancel_all(self) -> None:
        for cid in list(self.working):
            self.b.cancel(cid)
