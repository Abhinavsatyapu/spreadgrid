"""Core domain objects: orders, fills, positions, bars."""
from __future__ import annotations

import itertools
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1


class OrderType(str, Enum):
    MARKET = "MKT"
    LIMIT = "LMT"


class OrderStatus(str, Enum):
    PENDING_NEW = "PENDING_NEW"   # created locally, not acknowledged
    NEW = "NEW"                   # acknowledged by broker
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"

    @property
    def is_terminal(self) -> bool:
        return self in (OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED)


_seq = itertools.count(1)


def new_client_id(prefix: str = "SG") -> str:
    """Idempotent, unique client order id (safe to resend after reconnect)."""
    return f"{prefix}-{int(time.time())}-{next(_seq)}-{uuid.uuid4().hex[:6]}"


@dataclass
class Bar:
    ts: datetime
    symbol: str
    close: float
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    volume: Optional[float] = None


@dataclass
class Order:
    symbol: str
    side: Side
    qty: int
    order_type: OrderType = OrderType.LIMIT
    limit_price: Optional[float] = None
    client_id: str = field(default_factory=new_client_id)
    parent_id: Optional[str] = None          # pair-trade id this leg belongs to
    tag: str = ""                            # e.g. "spread:L2:open"
    status: OrderStatus = OrderStatus.PENDING_NEW
    filled_qty: int = 0
    avg_fill_price: float = 0.0
    broker_id: Optional[str] = None
    created_ts: Optional[datetime] = None
    reject_reason: str = ""

    @property
    def remaining(self) -> int:
        return self.qty - self.filled_qty

    @property
    def signed_qty(self) -> int:
        return self.side.sign * self.qty


@dataclass
class Fill:
    client_id: str
    symbol: str
    side: Side
    qty: int
    price: float
    ts: datetime
    commission: float = 0.0

    @property
    def signed_qty(self) -> int:
        return self.side.sign * self.qty


@dataclass
class Position:
    symbol: str
    qty: int = 0
    avg_price: float = 0.0
    realized_pnl: float = 0.0

    def apply(self, fill: Fill) -> None:
        """Average-cost accounting with correct handling of flips."""
        q = fill.signed_qty
        if self.qty == 0 or (self.qty > 0) == (q > 0):
            new_qty = self.qty + q
            self.avg_price = (self.avg_price * abs(self.qty) + fill.price * abs(q)) / abs(new_qty)
            self.qty = new_qty
        else:
            closing = min(abs(q), abs(self.qty))
            direction = 1 if self.qty > 0 else -1
            self.realized_pnl += closing * (fill.price - self.avg_price) * direction
            new_qty = self.qty + q
            if new_qty == 0:
                self.avg_price = 0.0
            elif (new_qty > 0) != (self.qty > 0):   # flipped through zero
                self.avg_price = fill.price
            self.qty = new_qty
        self.realized_pnl -= fill.commission

    def unrealized(self, mark: float) -> float:
        return self.qty * (mark - self.avg_price)
