"""Real-time streaming price feeds (push, not polling).

FinnhubStream  wss://ws.finnhub.io — real-time US trades, free key, up to 50 symbols per
               connection. Latency is typically well under a second from the exchange print.
               export FINNHUB_API_KEY=...
IBKRStream     IB Gateway / TWS streaming quotes (reqMktData). Needs the IBKR US market-data
               subscription; this is also the feed to use when IBKR executes the orders.

Both keep the last price and its exchange timestamp per symbol in memory and expose
quotes() like the polling providers, so the engine does not care which one it gets.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone

from .base import DataError, QuoteProvider

log = logging.getLogger("spreadgrid.stream")


class FinnhubStream(QuoteProvider):
    name = "finnhub_ws"
    URL = "wss://ws.finnhub.io?token={key}"
    MAX_SYMBOLS = 50

    def __init__(self, symbols: list[str], key: str | None = None):
        try:
            import websocket  # websocket-client
        except ImportError as e:
            raise DataError("pip install websocket-client") from e
        self.ws_mod = websocket
        self.key = key or os.environ.get("FINNHUB_API_KEY")
        if not self.key:
            raise DataError("set FINNHUB_API_KEY")
        if len(symbols) > self.MAX_SYMBOLS:
            raise DataError(f"Finnhub free tier streams at most {self.MAX_SYMBOLS} symbols per connection")
        self.symbols = list(dict.fromkeys(symbols))
        self._last: dict[str, tuple[float, datetime]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.connected = threading.Event()
        self.msgs = 0
        self._t = threading.Thread(target=self._run, name="finnhub-ws", daemon=True)
        self._t.start()

    # ---- websocket plumbing ------------------------------------------------
    def _on_open(self, ws):
        for s in self.symbols:
            ws.send(json.dumps({"type": "subscribe", "symbol": s}))
        self.connected.set()
        log.info("finnhub stream connected, %d symbols", len(self.symbols))

    def _on_message(self, ws, msg):
        try:
            d = json.loads(msg)
        except ValueError:
            return
        if d.get("type") != "trade":
            return
        with self._lock:
            for t in d.get("data", []):
                ts = datetime.fromtimestamp(t["t"] / 1000, timezone.utc)
                prev = self._last.get(t["s"])
                if prev is None or ts >= prev[1]:
                    self._last[t["s"]] = (float(t["p"]), ts)
            self.msgs += 1

    def _run(self):
        backoff = 1
        while not self._stop.is_set():
            ws = self.ws_mod.WebSocketApp(self.URL.format(key=self.key), on_open=self._on_open,
                                          on_message=self._on_message,
                                          on_error=lambda ws, e: log.warning("finnhub ws error: %s", e))
            ws.run_forever(ping_interval=20, ping_timeout=10)
            self.connected.clear()
            if self._stop.is_set():
                break
            log.warning("finnhub stream dropped; reconnecting in %ss", backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)

    # ---- QuoteProvider ---------------------------------------------------------
    def quotes(self, symbols):
        with self._lock:
            return {s: self._last[s] for s in symbols if s in self._last}

    def latency_ms(self) -> dict[str, float]:
        now = datetime.now(timezone.utc)
        with self._lock:
            return {s: (now - ts).total_seconds() * 1000 for s, (_, ts) in self._last.items()}

    def close(self):
        self._stop.set()


class IBKRStream(QuoteProvider):
    """Streaming quotes from IB Gateway; uses the mid of bid/ask when available, else last."""
    name = "ibkr_ws"

    def __init__(self, symbols: list[str], ib=None):
        try:
            import ib_async as ibm
        except ImportError:
            import ib_insync as ibm  # type: ignore
        self.ibm = ibm
        if ib is None:
            ib = ibm.IB()
            ib.connect(os.environ.get("IBKR_HOST", "127.0.0.1"), int(os.environ.get("IBKR_PORT", 4002)),
                       clientId=int(os.environ.get("IBKR_DATA_CLIENT_ID", 18)), timeout=15)
        self.ib = ib
        self.tickers = {}
        for s in symbols:
            c = ibm.Stock(s, "SMART", "USD")
            self.ib.qualifyContracts(c)
            self.tickers[s] = self.ib.reqMktData(c, "", False, False)

    def quotes(self, symbols):
        self.ib.sleep(0)
        out = {}
        for s in symbols:
            t = self.tickers.get(s)
            if not t:
                continue
            bid, ask, last = t.bid, t.ask, t.last
            px = (bid + ask) / 2 if bid and ask and bid > 0 and ask > 0 else last
            if px and px == px and px > 0:
                out[s] = (float(px), t.time or datetime.now(timezone.utc))
        return out

    def close(self):
        self.ib.disconnect()


def make_stream(kind: str, symbols: list[str]) -> QuoteProvider:
    if kind in ("finnhub", "finnhub_ws"):
        return FinnhubStream(symbols)
    if kind in ("ibkr", "ibkr_ws"):
        return IBKRStream(symbols)
    from .providers import make_quotes
    return make_quotes(kind)
