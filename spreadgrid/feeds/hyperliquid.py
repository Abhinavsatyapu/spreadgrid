"""Hyperliquid perp prices (HIP-3 stock perps on the `xyz` dex + XYZ100 as the Nasdaq-100 hedge).

  * WebSocket  wss://api.hyperliquid.xyz/ws  {"type":"allMids","dex":"xyz"}  -> every mid, pushed each
    block (sub-second). No API key. Runs 24/7, including when the US market is closed.
  * REST fallback  POST https://api.hyperliquid.xyz/info {"type":"allMids","dex":...} if the socket is
    silent for more than `stale_s` seconds.
  * Calibration: the strategy's beta / z-score history is the STOCK's daily closes. A perp trades
    close to the stock (and XYZ100 at ~41x QQQ), so each perp price is converted to a stock-equivalent
    price with  f = stock close / perp price at that same close  (re-done after every US close).
    All engine prices, sizes and P&L are in stock-equivalent units; real perp size = shares x f.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from datetime import datetime, timezone

from .base import DataError, QuoteProvider

log = logging.getLogger("spreadgrid.hyperliquid")
API = "https://api.hyperliquid.xyz/info"
WS = "wss://api.hyperliquid.xyz/ws"

# stock / ETF ticker -> Hyperliquid perp coin (checked against the live market list, Nov 2026)
DEFAULT_MAP = {
    "QQQ": "xyz:XYZ100",
    "MU": "xyz:MU", "AMD": "xyz:AMD", "NVDA": "xyz:NVDA", "WDC": "xyz:WDC", "AMAT": "xyz:AMAT",
    "ASML": "xyz:ASML", "SNDK": "xyz:SNDK", "INTC": "xyz:INTC", "TSM": "xyz:TSM", "AVGO": "xyz:AVGO",
    "MRVL": "xyz:MRVL", "LRCX": "xyz:LRCX", "AAPL": "xyz:AAPL", "MSFT": "xyz:MSFT", "GOOGL": "xyz:GOOGL",
    "META": "xyz:META", "AMZN": "xyz:AMZN", "ORCL": "xyz:ORCL", "TSLA": "xyz:TSLA", "SMH": "xyz:SMH",
    "STX": "para:STX",
}


def _load_map() -> dict:
    import pathlib
    f = pathlib.Path(__file__).resolve().parents[2] / "config/perp_universe.json"
    try:
        return json.load(open(f))["map"]
    except Exception:
        return {}


DEFAULT_MAP = {**DEFAULT_MAP, **_load_map()}       # every stock/ETF perp listed on Hyperliquid


def watch_only() -> set:
    """Tickers tracked but never traded (foreign listings: their close is not at 16:00 ET)."""
    import pathlib
    f = pathlib.Path(__file__).resolve().parents[2] / "config/perp_universe.json"
    try:
        return set(json.load(open(f)).get("watch_only", []))
    except Exception:
        return set()


def hl_post(body: dict, timeout: float = 10.0):
    req = urllib.request.Request(API, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def perp_price_at(coin: str, ts_ms: int) -> float | None:
    """Perp price at a moment (close of the 1-minute candle that contains it)."""
    try:
        c = hl_post({"type": "candleSnapshot", "req": {"coin": coin, "interval": "1m",
                                                         "startTime": ts_ms - 10 * 60_000, "endTime": ts_ms}})
        return float(c[-1]["c"]) if c else None
    except Exception as e:
        log.warning("candle %s failed: %s", coin, e)
        return None


def hl_candles(coin: str, interval: str = "5m", bars: int = 1000, end_ms: int | None = None,
               with_n: bool = False) -> list:
    """[(close_time_ms, close)] for the last `bars` candles of a perp (Hyperliquid keeps ~5000);
    with_n=True adds the candle's trade count: [(close_time_ms, close, n_trades)]."""
    step = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}[interval]
    end = end_ms or int(time.time() * 1000)
    try:
        c = hl_post({"type": "candleSnapshot", "req": {"coin": coin, "interval": interval,
                                                         "startTime": end - bars * step, "endTime": end}})
        if with_n:
            return [(int(x["T"]), float(x["c"]), int(x.get("n", 0))) for x in c]
        return [(int(x["T"]), float(x["c"])) for x in c]
    except Exception as e:
        log.warning("candles %s failed: %s", coin, e)
        return []


class HyperliquidStream(QuoteProvider):
    name = "hyperliquid_ws"

    def __init__(self, tickers: list[str], mapping: dict | None = None, stale_s: float = 10.0):
        try:
            import websocket
        except ImportError as e:
            raise DataError("pip install websocket-client") from e
        self.ws_mod = websocket
        m = mapping or DEFAULT_MAP
        missing = [t for t in tickers if t not in m]
        if missing:
            log.warning("no Hyperliquid perp for %s; they are skipped", missing)
        self.map = {t: m[t] for t in tickers if t in m}
        self.coin_to_t = {c: t for t, c in self.map.items()}
        self.dexes = sorted({c.split(":")[0] for c in self.map.values() if ":" in c})
        self.factor = {t: 1.0 for t in self.map}          # stock-equivalent calibration
        self._raw: dict[str, tuple[float, datetime]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.last_msg = 0.0
        self.mode = "websocket"
        self._rest_only_until = 0.0
        self.msgs = 0
        self.stale_s = stale_s
        threading.Thread(target=self._run, name="hl-ws", daemon=True).start()
        threading.Thread(target=self._rest_guard, name="hl-rest", daemon=True).start()

    # ---- ingest -------------------------------------------------------------
    def _ingest(self, mids: dict, src: str):
        now = datetime.now(timezone.utc)
        with self._lock:
            for coin, px in mids.items():
                t = self.coin_to_t.get(coin)
                if t:
                    self._raw[t] = (float(px), now)
            self.last_msg = time.time()
            self.msgs += 1

    def _on_message(self, ws, msg):
        try:
            d = json.loads(msg)
        except ValueError:
            return
        if d.get("channel") == "allMids":
            self._ingest(d.get("data", {}).get("mids", {}), "ws")

    def _on_error(self, ws, e):
        if "15 connections" in str(e):
            # shared cloud IP already holds Hyperliquid's per-IP socket limit: poll REST for 15 min
            self._rest_only_until = time.time() + 900
            if self.mode != "rest":
                log.warning("Hyperliquid refuses more sockets from this server's shared IP; "
                            "using REST polling (every 2 s) for 15 min, then retrying the socket")
            self.mode = "rest"
        else:
            log.debug("hl ws error: %s", e)

    def _on_open(self, ws):
        try:
            for dex in self.dexes:
                ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "allMids", "dex": dex}}))
        except Exception:
            return
        self.mode = "websocket"
        log.info("hyperliquid stream connected: dexes %s, %d markets", self.dexes, len(self.map))

    def _run(self):
        backoff = 1
        while not self._stop.is_set():
            if time.time() < self._rest_only_until:
                time.sleep(5)
                continue
            ws = self.ws_mod.WebSocketApp(WS, on_open=self._on_open, on_message=self._on_message,
                                          on_error=self._on_error)
            ws.run_forever(ping_interval=30, ping_timeout=10)
            if self._stop.is_set():
                break
            if time.time() < self._rest_only_until:
                continue
            log.info("hyperliquid stream dropped; reconnecting in %ss (REST polling meanwhile)", backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)

    def _rest_guard(self):
        while not self._stop.is_set():
            if time.time() - self.last_msg > (2 if self.mode == "rest" else self.stale_s):
                for dex in self.dexes:
                    try:
                        self._ingest(hl_post({"type": "allMids", "dex": dex}), "rest")
                    except Exception as e:
                        log.warning("hl REST fallback %s failed: %s", dex, e)
            time.sleep(2)

    # ---- calibration ----------------------------------------------------------
    def calibrate(self, closes: dict[str, float], close_ts_ms: int) -> dict:
        """f = stock close / perp price at that close, per ticker."""
        out = {}
        order = sorted(self.map, key=lambda t: t != "QQQ")          # the index hedge first (it matters most)
        for t in order:
            coin = self.map[t]
            if t not in closes:
                continue
            time.sleep(0.8)                                          # stay under the shared-IP rate limit
            p = perp_price_at(coin, close_ts_ms)
            if p and p > 0:
                self.factor[t] = closes[t] / p
                out[t] = self.factor[t]
        log.info("calibrated %d perps to stock closes", len(out))
        return out

    # ---- funding ----------------------------------------------------------------
    def funding(self, max_age_s: float = 600.0) -> dict:
        """Current hourly funding rate per ticker (one metaAndAssetCtxs call per dex, cached)."""
        now = time.time()
        if now - getattr(self, "_fund_ts", 0.0) < max_age_s:
            return self._fund
        rates = {}
        for dex in self.dexes:
            try:
                meta, ctx = hl_post({"type": "metaAndAssetCtxs", "dex": dex})
            except Exception as e:
                log.debug("funding %s failed: %s", dex, e)
                continue
            for u, c in zip(meta.get("universe", []), ctx):
                t = self.coin_to_t.get(u["name"])
                if t and c.get("funding") is not None:
                    rates[t] = float(c["funding"])
        self._fund_ts = now
        self._fund = rates or getattr(self, "_fund", {})
        return self._fund

    # ---- QuoteProvider ----------------------------------------------------------
    def raw(self) -> dict:
        with self._lock:
            return dict(self._raw)

    def quotes(self, symbols):
        with self._lock:
            return {s: (self._raw[s][0] * self.factor.get(s, 1.0), self._raw[s][1])
                    for s in symbols if s in self._raw}

    def close(self):
        self._stop.set()
