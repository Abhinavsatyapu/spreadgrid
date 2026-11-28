"""Position book, P&L and financing accounting."""
from __future__ import annotations

from .models import Fill, Position


class Portfolio:
    def __init__(self, capital: float, borrow_rate_annual: float, bars_per_year: int):
        self.capital = capital
        self.borrow_rate = borrow_rate_annual
        self.bars_per_year = bars_per_year
        self.positions: dict[str, Position] = {}
        self.borrow_paid = 0.0
        self.commissions = 0.0
        self.n_fills = 0
        self.traded_notional = 0.0

    def on_fill(self, f: Fill) -> None:
        pos = self.positions.setdefault(f.symbol, Position(f.symbol))
        pos.apply(f)
        self.commissions += f.commission
        self.n_fills += 1
        self.traded_notional += f.qty * f.price

    def qty(self, sym: str) -> int:
        p = self.positions.get(sym)
        return p.qty if p else 0

    def qtys(self) -> dict[str, int]:
        return {s: p.qty for s, p in self.positions.items() if p.qty}

    def accrue_borrow(self, prices: dict) -> None:
        """Charge stock-borrow fee on short notional for one bar."""
        short = sum(-p.qty * prices.get(s, 0) for s, p in self.positions.items() if p.qty < 0)
        fee = short * self.borrow_rate / self.bars_per_year
        self.borrow_paid += fee

    def realized(self) -> float:
        return sum(p.realized_pnl for p in self.positions.values())

    def unrealized(self, prices: dict) -> float:
        return sum(p.unrealized(prices[s]) for s, p in self.positions.items() if p.qty and s in prices)

    def equity(self, prices: dict) -> float:
        return self.capital + self.realized() + self.unrealized(prices) - self.borrow_paid

    def gross(self, prices: dict) -> float:
        return sum(abs(p.qty) * prices.get(s, 0) for s, p in self.positions.items())

    def net(self, prices: dict) -> float:
        return sum(p.qty * prices.get(s, 0) for s, p in self.positions.items())
