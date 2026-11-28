"""Interactive Brokers adapter (TWS / IB Gateway) via ib_async (ib_insync successor).

    pip install ib_async
    IB Gateway -> Configure -> API: enable socket clients, port 4002 (paper) / 4001 (live)

Env: IBKR_HOST (127.0.0.1), IBKR_PORT (4002), IBKR_CLIENT_ID (17), IBKR_ACCOUNT (optional).

Start with the PAPER account (port 4002). This adapter has not been run against a
live gateway from this build environment — validate it in paper first.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

from ..models import Fill, Order, OrderStatus, OrderType, Side
from .base import Broker

log = logging.getLogger("spreadgrid.ibkr")

_STATUS = {"PendingSubmit": OrderStatus.PENDING_NEW, "PreSubmitted": OrderStatus.NEW,
           "Submitted": OrderStatus.NEW, "Filled": OrderStatus.FILLED,
           "Cancelled": OrderStatus.CANCELED, "ApiCancelled": OrderStatus.CANCELED,
           "Inactive": OrderStatus.REJECTED}


class IBKRBroker(Broker):
    def __init__(self):
        super().__init__()
        try:
            import ib_async as ib
        except ImportError:
            try:
                import ib_insync as ib  # type: ignore
            except ImportError as e:
                raise RuntimeError("pip install ib_async") from e
        self.ibm = ib
        self.ib = ib.IB()
        self._orders: dict[str, Order] = {}
        self._trades = {}
        self._contracts = {}
        self.account = os.environ.get("IBKR_ACCOUNT", "")

    def connect(self) -> None:
        self.ib.connect(os.environ.get("IBKR_HOST", "127.0.0.1"), int(os.environ.get("IBKR_PORT", 4002)),
                        clientId=int(os.environ.get("IBKR_CLIENT_ID", 17)), timeout=15)
        self.ib.execDetailsEvent += self._on_exec
        self.ib.orderStatusEvent += self._on_status
        self.ib.errorEvent += lambda reqId, code, msg, *a: log.warning("IB %s %s: %s", reqId, code, msg)
        log.info("connected to IBKR, accounts=%s", self.ib.managedAccounts())

    def _contract(self, sym: str):
        if sym not in self._contracts:
            c = self.ibm.Stock(sym, "SMART", "USD")
            self.ib.qualifyContracts(c)
            self._contracts[sym] = c
        return self._contracts[sym]

    def submit(self, order: Order) -> None:
        if order.client_id in self._orders:
            return
        act = "BUY" if order.side is Side.BUY else "SELL"
        if order.order_type is OrderType.MARKET:
            io = self.ibm.MarketOrder(act, order.qty)
        else:
            io = self.ibm.LimitOrder(act, order.qty, order.limit_price)
        io.orderRef = order.client_id          # our idempotency key, visible in TWS
        io.tif = "DAY"
        io.outsideRth = False
        if self.account:
            io.account = self.account
        t = self.ib.placeOrder(self._contract(order.symbol), io)
        order.broker_id = str(t.order.orderId)
        order.status = OrderStatus.NEW
        order.created_ts = datetime.now(timezone.utc)
        self._orders[order.client_id] = order
        self._trades[order.client_id] = t
        self.on_order(order)

    def _by_ref(self, trade):
        return self._orders.get(getattr(trade.order, "orderRef", ""))

    def _on_status(self, trade) -> None:
        o = self._by_ref(trade)
        if not o:
            return
        st = _STATUS.get(trade.orderStatus.status)
        if st and st != OrderStatus.FILLED:   # fills are driven by executions
            if o.filled_qty and st == OrderStatus.NEW:
                st = OrderStatus.PARTIALLY_FILLED
            o.status = st
            self.on_order(o)

    def _on_exec(self, trade, fill) -> None:
        o = self._by_ref(trade)
        if not o:
            return
        e = fill.execution
        comm = 0.0
        try:
            comm = fill.commissionReport.commission or 0.0
        except Exception:
            pass
        f = Fill(o.client_id, o.symbol, o.side, int(e.shares), float(e.price),
                 datetime.now(timezone.utc), comm)
        o.avg_fill_price = (o.avg_fill_price * o.filled_qty + f.price * f.qty) / (o.filled_qty + f.qty)
        o.filled_qty += f.qty
        o.status = OrderStatus.FILLED if o.remaining <= 0 else OrderStatus.PARTIALLY_FILLED
        self.on_fill(f)
        self.on_order(o)

    def cancel(self, client_id: str) -> None:
        t = self._trades.get(client_id)
        if t and not self._orders[client_id].status.is_terminal:
            self.ib.cancelOrder(t.order)

    def positions(self) -> dict[str, int]:
        out = {}
        for p in self.ib.positions(self.account or ""):
            if p.contract.secType == "STK":
                out[p.contract.symbol] = out.get(p.contract.symbol, 0) + int(p.position)
        return {k: v for k, v in out.items() if v}

    def open_orders(self) -> list[Order]:
        return [o for o in self._orders.values() if not o.status.is_terminal]

    def poll(self) -> None:
        self.ib.sleep(0)      # let the event loop dispatch callbacks

    def close(self) -> None:
        self.ib.disconnect()
