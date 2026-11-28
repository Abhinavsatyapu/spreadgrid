"""Market-data provider contracts.

HistoryProvider  -> pandas Series of closes (split/dividend adjusted where the
                    source supports it) for warm-up and backtests.
QuoteProvider    -> latest trade/mid price per symbol for live trading.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

import pandas as pd

INTERVAL_BARS_PER_YEAR = {"1wk": 52, "1d": 252, "60m": 252 * 7, "30m": 252 * 13,
                          "15m": 252 * 26, "5m": 252 * 78, "1m": 252 * 390}


class HistoryProvider(ABC):
    name = "base"

    @abstractmethod
    def history(self, symbol: str, interval: str, bars: int) -> pd.Series:
        """Return a Series indexed by timestamp (ascending), most recent `bars` closes."""

    def history_many(self, symbols: list[str], interval: str, bars: int) -> pd.DataFrame:
        cols = {s: self.history(s, interval, bars) for s in symbols}
        return pd.DataFrame(cols).sort_index()


class QuoteProvider(ABC):
    name = "base"

    @abstractmethod
    def quotes(self, symbols: list[str]) -> dict[str, tuple[float, datetime]]:
        """symbol -> (price, exchange timestamp). Missing symbols are omitted."""

    def close(self) -> None:
        pass


class DataError(RuntimeError):
    pass
