"""Concrete data providers. All network access lives here.

  yfinance     free, no key; history (adjusted) + polled quotes (~15s fresh in RTH)
  alphavantage key in ALPHAVANTAGE_API_KEY; premium key needed for full daily
               history / intraday months; realtime entitlement for live quotes
  finnhub      key in FINNHUB_API_KEY; free tier gives real-time US quotes
               (REST /quote). History candles need a paid plan -> pair with yfinance
  csv          offline files (data/<SYM>_<interval>.csv) — testing only
"""
from __future__ import annotations

import io
import json
import logging
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .base import DataError, HistoryProvider, QuoteProvider

log = logging.getLogger("spreadgrid.feeds")


def _get(url: str, timeout: float = 15.0, retries: int = 3) -> bytes:
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "spreadgrid/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # network errors, 5xx
            last = e
            time.sleep(1.5 * (i + 1))
    raise DataError(f"GET failed after {retries} tries: {url.split('?')[0]}: {last}")


# ----------------------------------------------------------------- CSV
class CSVProvider(HistoryProvider):
    name = "csv"

    def __init__(self, directory: str = "data"):
        self.dir = Path(directory)

    def history(self, symbol: str, interval: str, bars: int) -> pd.Series:
        tag = {"1wk": "weekly", "1d": "daily"}.get(interval, interval)
        cands = [self.dir / f"{symbol}_{interval}.csv", self.dir / f"{symbol}_{tag}.csv"]
        f = next((c for c in cands if c.exists()), None)
        if f is None:
            raise DataError(f"no CSV for {symbol} {interval} in {self.dir}")
        df = pd.read_csv(f, parse_dates=["timestamp"]).set_index("timestamp").sort_index()
        col = "adjusted close" if "adjusted close" in df else "close"
        return df[col].astype(float).tail(bars).rename(symbol)


# ----------------------------------------------------------------- yfinance
class YFinanceProvider(HistoryProvider, QuoteProvider):
    name = "yfinance"
    _period = {"1wk": "max", "1d": "max", "60m": "730d", "30m": "60d", "15m": "60d",
               "5m": "60d", "1m": "7d"}

    def __init__(self):
        try:
            import yfinance  # noqa: F401
        except ImportError as e:
            raise DataError("pip install yfinance") from e
        import yfinance as yf
        self.yf = yf

    def history(self, symbol: str, interval: str, bars: int) -> pd.Series:
        df = self.yf.Ticker(symbol).history(period=self._period.get(interval, "max"),
                                            interval=interval, auto_adjust=True)
        if df is None or df.empty:
            raise DataError(f"yfinance returned no data for {symbol} {interval}")
        s = df["Close"].astype(float)
        s.index = pd.to_datetime(s.index).tz_localize(None) if s.index.tz is not None else s.index
        return s.tail(bars).rename(symbol)

    def quotes(self, symbols):
        out = {}
        for s in symbols:
            try:
                fi = self.yf.Ticker(s).fast_info
                px = float(fi["last_price"])
                if px > 0:
                    out[s] = (px, datetime.now(timezone.utc))
            except Exception as e:
                log.warning("yfinance quote %s failed: %s", s, e)
        return out


# ----------------------------------------------------------------- Alpha Vantage
class AlphaVantageProvider(HistoryProvider, QuoteProvider):
    name = "alphavantage"
    BASE = "https://www.alphavantage.co/query?"

    def __init__(self, key: str | None = None, entitlement: str | None = None):
        self.key = key or os.environ.get("ALPHAVANTAGE_API_KEY")
        if not self.key:
            raise DataError("set ALPHAVANTAGE_API_KEY")
        self.entitlement = entitlement or os.environ.get("ALPHAVANTAGE_ENTITLEMENT", "")
        self._last = 0.0

    def _q(self, **params) -> bytes:
        wait = 1.05 - (time.time() - self._last)        # free tier: 1 req/s
        if wait > 0:
            time.sleep(wait)
        params["apikey"] = self.key
        if self.entitlement:
            params["entitlement"] = self.entitlement
        self._last = time.time()
        raw = _get(self.BASE + urllib.parse.urlencode(params))
        if raw[:1] == b"{":
            msg = json.loads(raw)
            if any(k in msg for k in ("Note", "Information", "Error Message")):
                raise DataError(f"Alpha Vantage: {list(msg.values())[0]}")
        return raw

    def history(self, symbol, interval, bars):
        if interval == "1wk":
            raw = self._q(function="TIME_SERIES_WEEKLY_ADJUSTED", symbol=symbol, datatype="csv")
        elif interval == "1d":
            raw = self._q(function="TIME_SERIES_DAILY_ADJUSTED", symbol=symbol,
                          outputsize="full" if bars > 100 else "compact", datatype="csv")
        else:
            raw = self._q(function="TIME_SERIES_INTRADAY", symbol=symbol,
                          interval=interval.replace("m", "min"), outputsize="full",
                          extended_hours="false", datatype="csv")
        df = pd.read_csv(io.BytesIO(raw), parse_dates=["timestamp"]).set_index("timestamp").sort_index()
        col = "adjusted close" if "adjusted close" in df else ("adjusted_close" if "adjusted_close" in df else "close")
        return df[col].astype(float).tail(bars).rename(symbol)

    def quotes(self, symbols):
        out = {}
        raw = self._q(function="REALTIME_BULK_QUOTES", symbol=",".join(symbols))
        try:
            for row in json.loads(raw).get("data", []):
                out[row["symbol"]] = (float(row["close"]), datetime.now(timezone.utc))
        except Exception as e:
            log.warning("AV bulk quotes parse failed (%s); falling back to GLOBAL_QUOTE", e)
            for s in symbols:
                g = json.loads(self._q(function="GLOBAL_QUOTE", symbol=s)).get("Global Quote", {})
                if g.get("05. price"):
                    out[s] = (float(g["05. price"]), datetime.now(timezone.utc))
        return out


# ----------------------------------------------------------------- Finnhub
class FinnhubProvider(QuoteProvider):
    name = "finnhub"

    def __init__(self, key: str | None = None):
        self.key = key or os.environ.get("FINNHUB_API_KEY")
        if not self.key:
            raise DataError("set FINNHUB_API_KEY")

    def quotes(self, symbols):
        out = {}
        for s in symbols:
            try:
                d = json.loads(_get(f"https://finnhub.io/api/v1/quote?symbol={s}&token={self.key}"))
                if d.get("c"):
                    out[s] = (float(d["c"]), datetime.fromtimestamp(d.get("t", time.time()), timezone.utc))
            except Exception as e:
                log.warning("finnhub quote %s failed: %s", s, e)
        return out


def make_history(kind: str, csv_dir: str = "data") -> HistoryProvider:
    return {"yfinance": YFinanceProvider, "alphavantage": AlphaVantageProvider,
            "csv": lambda: CSVProvider(csv_dir)}[kind]()


def make_quotes(kind: str) -> QuoteProvider:
    return {"yfinance": YFinanceProvider, "alphavantage": AlphaVantageProvider,
            "finnhub": FinnhubProvider}[kind]()
