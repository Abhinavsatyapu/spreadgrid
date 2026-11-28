"""Simulated broker used for backtests and paper trading.

Models: commissions (per-share with minimum), slippage in bps against the
order, limit-price crossing, optional fill delay (orders rest until the next
market update), and optional partial fills — so the OMS's leg-risk handling is
exercised, not just the happy path.
"""
from __future__ import annotations

import random
from datetime import datetime
from typing import Optional

from ..config import CostModel
from ..models import Fill, Order, OrderStatus, OrderType, Side
from .base import Broker


class PaperBroker(Broker):
    def __init__(self, costs: CostModel, fill_on_submit: bool = True,
                 partial_fill_prob: float = 0.0, seed: int = 7):
        super().__init__()
        self.c = costs
        self.fill_on_submit = fill_on_submit
        self.partial_p = partial_fill_prob
        self.rng = random.Random(seed)
        self.prices: dict[str, float] = {}
        self.ts: Optional[datetime] = None
        self._orders: dict[str, Order] = {}
        self._pos: dict[str, int] = {}
        self.cash_balance = 0.0
        self.total_commission = 0.0

    def connect(self) -> None:
        pass

    # market data hook (backtest engine / live feed calls this)
    def update_market(self, prices: dict[str, float], ts: datetime) -> None:
        self.prices.update({k: v for k, v in prices.items() if v})
        self.ts = ts
        for o in list(self._orders.values()):
            if not o.status.is_terminal:
                self._try_fill(o)

    def submit(self, order: Order) -> None:
        if order.client_id in self._orders:
            return  # idempotent
        order.status = OrderStatus.NEW
        order.created_ts = self.ts
        self._orders[order.client_id] = order
        self.on_order(order)
        if self.fill_on_submit:
            self._try_fill(order)

    def _try_fill(self, o: Order) -> None:
        px = self.prices.get(o.symbol)
        if not px:
            return
        slip = px * self.c.slippage_bps / 1e4 * o.side.sign
        fill_px = px + slip
        if o.order_type == OrderType.LIMIT and o.limit_price is not None:
            if (o.side is Side.BUY and fill_px > o.limit_price) or \
               (o.side is Side.SELL and fill_px < o.limit_price):
                return  # not marketable at this price
        qty = o.remaining
        if self.partial_p and qty > 1 and self.rng.random() < self.partial_p:
            qty = max(1, int(qty * self.rng.uniform(0.2, 0.8)))
        comm = max(self.c.commission_min, qty * self.c.commission_per_share)
        f = Fill(o.client_id, o.symbol, o.side, qty, fill_px, self.ts, comm)
        o.avg_fill_price = (o.avg_fill_price * o.filled_qty + fill_px * qty) / (o.filled_qty + qty)
        o.filled_qty += qty
        o.status = OrderStatus.FILLED if o.remaining == 0 else OrderStatus.PARTIALLY_FILLED
        self._pos[o.symbol] = self._pos.get(o.symbol, 0) + f.signed_qty
        self.cash_balance -= f.signed_qty * fill_px + comm
        self.total_commission += comm
        self.on_fill(f)
        self.on_order(o)

    def cancel(self, client_id: str) -> None:
        o = self._orders.get(client_id)
        if o and not o.status.is_terminal:
            o.status = OrderStatus.CANCELED
            self.on_order(o)

    def positions(self) -> dict[str, int]:
        return {k: v for k, v in self._pos.items() if v}

    def open_orders(self) -> list[Order]:
        return [o for o in self._orders.values() if not o.status.is_terminal]

    def cash(self) -> float:
        return self.cash_balance
