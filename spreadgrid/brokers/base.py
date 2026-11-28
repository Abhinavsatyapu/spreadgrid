"""Broker adapter contract. Every venue implements exactly this."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable

from ..models import Fill, Order


class Broker(ABC):
    """Fills are pushed to `on_fill`; order status changes to `on_order`."""

    def __init__(self):
        self.on_fill: Callable[[Fill], None] = lambda f: None
        self.on_order: Callable[[Order], None] = lambda o: None

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def submit(self, order: Order) -> None:
        """Must be idempotent on order.client_id (resubmitting is a no-op)."""

    @abstractmethod
    def cancel(self, client_id: str) -> None: ...

    @abstractmethod
    def positions(self) -> dict[str, int]:
        """Broker's view of positions — the source of truth for reconciliation."""

    @abstractmethod
    def open_orders(self) -> list[Order]: ...

    def cash(self) -> float | None:
        return None

    def poll(self) -> None:
        """Process pending events (sockets/REST); called by the engine loop."""

    def close(self) -> None:
        pass
