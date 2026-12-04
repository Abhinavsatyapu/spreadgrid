"""Shared Hyperliquid REST feed for disk-less hosts (Render), one poller per process for the grid and stat-arb.

Why: Hyperliquid allows 15 websockets per IP and Render's free plan shares its egress IP, so the grid's
websocket was refused ("Cannot open more than 15 connections"). This hub uses only the public info endpoint:

  allMids      one request per dex (SG_QUOTE_DEXES, default xyz,para,io), every MIDS_S seconds       weight 2 each
  candleSnapshot  1m candles of the grid clock coin (xyz:XYZ100), every CLOCK_S   weight 20

The grid's bar clock is "every 100 trades of xyz:XYZ100". The 1m candle field n is the exact trade count of
each minute (checked against the box websocket recorder: equal or higher in every minute), so new trades are
the increase of n since the last poll, priced at the minute's close (= its last trade). Ticker / TLT marks come
from allMids (mid instead of last trade: a basis-point difference). Budget at the defaults: about 280 weight/min,
under a quarter of the 1200/min per-IP limit; any error or HTTP 429 backs off 2, 4, ... 60 s for that request.
After a gap longer than GAP_S the backlog is not replayed (like a websocket outage: trades missed while down
are not counted, so no burst of instant bars)."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger(__name__)
INFO = "https://api.hyperliquid.xyz/info"
MIDS_S, CLOCK_S, GAP_S, STALE_S = 2.0, 6.0, 150.0, 30.0
# Low-latency mids: one public websocket (allMids on each dex) pushes every price change as it happens
# (sub-second). REST polling above is only the fallback, used while the socket is silent for WS_STALE_S.
# Hyperliquid allows 15 sockets per IP; if a shared cloud IP is already full the socket is refused
# ("15 connections"): REST every MIDS_S seconds for WS_RETRY_S, then the socket is tried again.
WS_URL = "wss://api.hyperliquid.xyz/ws"
WS_STALE_S, WS_RETRY_S = 5.0, 900.0
WEIGHT = {"allMids": 2, "candleSnapshot": 20}


def _post(body: dict, timeout: float = 10.0):
    r = urllib.request.Request(INFO, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as f:
        return json.load(f)


class _Backoff:
    def __init__(self):
        self.k, self.until = 0, 0.0

    def ok(self):
        self.k, self.until = 0, 0.0

    def fail(self):
        self.k += 1
        self.until = time.time() + min(60.0, 2.0 ** self.k)

    def ready(self):
        return time.time() >= self.until


class FeedHub:
    rest_source = "Hyperliquid REST (allMids + 1m candle trade counts)"

    @property
    def source(self):
        return ("Hyperliquid websocket allMids (push) + REST fallback" if getattr(self, "ws_ts", 0) and self.ws_fresh()
                else self.rest_source)

    def price_age(self) -> float:
        """Seconds since the latest price snapshot was received (websocket push or REST poll)."""
        return self.now() - self.mids_ts if self.mids_ts else float("inf")

    def __init__(self, dexes=tuple(d for d in os.environ.get("SG_QUOTE_DEXES", "xyz,para,io").split(",") if d), clock_coin: str | None = "xyz:XYZ100", post=_post,
                 mids_s: float = MIDS_S, clock_s: float = CLOCK_S, clock=time.time):
        self.dexes, self.clock_coin, self.post, self.now = tuple(dexes), clock_coin, post, clock
        self.mids_s, self.clock_s = mids_s, clock_s
        self.mids: dict[str, float] = {}
        self.mids_ts = 0.0
        self.clock_ts = 0.0
        self.clock_px = float("nan")
        self._n: dict[int, int] = {}          # candle start ms -> trades already counted
        self._last_clock_poll = 0.0
        self._queue: list[dict] = []
        self.lock = threading.Lock()
        self.bo = {"mids": _Backoff(), "clock": _Backoff()}
        self.polls = {"mids": 0, "clock": 0}
        self.errors = {"mids": 0, "clock": 0}
        self.rate_limited = 0
        self.last_error = ""
        self.trades_counted = 0
        self.weight_log: list[tuple[float, int]] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # websocket state (mids only; the trade-count clock stays on 1m candles)
        self.use_ws = os.environ.get("SG_MIDS_WS", "1") != "0"
        self.ws_ts = 0.0                       # last pushed allMids message
        self.ws_msgs = 0
        self.ws_connected = False
        self.ws_refused_until = 0.0
        self.ws_last_error = ""
        self.ws_connects = 0
        self.mids_src = ""                     # "websocket" or "rest": where the latest snapshot came from

    # ------------------------------------------------------------ polling
    def _w(self, kind):
        t = self.now()
        self.weight_log.append((t, WEIGHT[kind]))
        while self.weight_log and self.weight_log[0][0] < t - 60:
            self.weight_log.pop(0)

    def _err(self, kind, e):
        self.errors[kind] += 1
        if isinstance(e, urllib.error.HTTPError) and e.code == 429:
            self.rate_limited += 1
        self.last_error = f"{kind}: {type(e).__name__} {getattr(e, 'code', '')}".strip()
        self.bo[kind].fail()
        log.warning("feed %s poll failed (%s); backing off", kind, self.last_error)

    def poll_mids(self):
        out = {}
        try:
            for d in self.dexes:
                self._w("allMids")
                m = self.post({"type": "allMids", "dex": d})
                out.update({k: float(v) for k, v in m.items()})
        except Exception as e:  # noqa: BLE001
            return self._err("mids", e)
        with self.lock:
            self.mids.update(out)
            self.mids_ts = self.now()
            self.mids_src = "rest"
        self.polls["mids"] += 1
        self.bo["mids"].ok()

    # ------------------------------------------------------------ websocket (low-latency mids)
    def ws_fresh(self) -> bool:
        return bool(self.ws_ts) and self.now() - self.ws_ts <= WS_STALE_S

    def on_ws_message(self, msg):
        try:
            d = json.loads(msg) if isinstance(msg, (str, bytes)) else msg
        except ValueError:
            return
        if not isinstance(d, dict) or d.get("channel") != "allMids":
            return
        mids = (d.get("data") or {}).get("mids") or {}
        out = {}
        for k, v in mids.items():
            try:
                out[k] = float(v)
            except (TypeError, ValueError):
                continue
        if not out:
            return
        t = self.now()
        with self.lock:
            self.mids.update(out)
            self.mids_ts = t
            self.mids_src = "websocket"
        self.ws_ts = t
        self.ws_msgs += 1

    def on_ws_error(self, e):
        self.ws_last_error = f"{type(e).__name__}: {e}"[:200]
        if "15 connections" in str(e) or "Cannot open more" in str(e):
            self.ws_refused_until = self.now() + WS_RETRY_S
            log.warning("feed websocket refused (shared IP holds Hyperliquid's 15-socket limit); "
                        "REST every %.0fs for %.0f min, then retrying", self.mids_s, WS_RETRY_S / 60)

    def _ws_loop(self):
        try:
            import websocket  # websocket-client
        except ImportError:
            log.warning("websocket-client not installed: mids stay on REST polling")
            return
        backoff = 1.0
        while not self._stop.is_set():
            if self.now() < self.ws_refused_until:
                self._stop.wait(5)
                continue

            def on_open(ws):
                for d in self.dexes:
                    ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "allMids", "dex": d}}))
                self.ws_connected = True
                self.ws_connects += 1
                log.info("feed websocket connected: allMids on %s (push, sub-second)", ",".join(self.dexes))

            app = websocket.WebSocketApp(WS_URL, on_open=on_open,
                                         on_message=lambda ws, m: self.on_ws_message(m),
                                         on_error=lambda ws, e: self.on_ws_error(e))
            t0 = self.now()
            try:
                app.run_forever(ping_interval=20, ping_timeout=10)
            except Exception as e:  # noqa: BLE001
                self.on_ws_error(e)
            self.ws_connected = False
            if self._stop.is_set():
                break
            if self.now() - t0 > 60:
                backoff = 1.0
            log.info("feed websocket closed (%s); REST meanwhile, reconnect in %.0fs", self.ws_last_error or "no error", backoff)
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 60.0)

    def poll_clock(self):
        t = self.now()
        start = int((t - 180) * 1000) // 60000 * 60000
        try:
            self._w("candleSnapshot")
            cs = self.post({"type": "candleSnapshot", "req": {"coin": self.clock_coin, "interval": "1m",
                                                               "startTime": start, "endTime": int(t * 1000)}})
        except Exception as e:  # noqa: BLE001
            return self._err("clock", e)
        cs = sorted((c for c in cs if "n" in c), key=lambda c: c["t"])
        gap = self._last_clock_poll and t - self._last_clock_poll > GAP_S
        new = []
        if not self._last_clock_poll or gap:     # (re)start: take the current counts as the baseline
            for c in cs:
                self._n[c["t"]] = int(c["n"])
            if gap:
                log.warning("feed clock gap %.0fs: backlog not replayed (as after a websocket outage)", t - self._last_clock_poll)
        else:
            for c in cs:
                d = int(c["n"]) - self._n.get(c["t"], 0)
                if d > 0:
                    px = float(c["c"])
                    ts = min(int(c["T"]), int(t * 1000))
                    new += [{"coin": self.clock_coin, "px": px, "time": ts, "synthetic": True}] * d
                    self._n[c["t"]] = int(c["n"])
        for k in [k for k in self._n if k < start - 120000]:
            del self._n[k]
        if cs:
            self.clock_px = float(cs[-1]["c"])
        with self.lock:
            self._queue += new
            self.clock_ts = t
        self.trades_counted += len(new)
        self._last_clock_poll = t
        self.polls["clock"] += 1
        self.bo["clock"].ok()

    def step(self):
        t = self.now()
        # REST mids only when the websocket is not delivering (fallback)
        if not self.ws_fresh() and self.bo["mids"].ready() and t - self.mids_ts >= self.mids_s:
            self.poll_mids()
        if self.clock_coin and self.bo["clock"].ready() and t - self._last_clock_poll >= self.clock_s:
            self.poll_clock()

    def start(self):
        if self._thread and self._thread.is_alive():
            return self

        def loop():
            while not self._stop.is_set():
                try:
                    self.step()
                except Exception as e:  # noqa: BLE001
                    log.exception("feed hub step: %r", e)
                self._stop.wait(0.5)
        self._thread = threading.Thread(target=loop, name="feed-hub", daemon=True)
        self._thread.start()
        if self.use_ws:
            threading.Thread(target=self._ws_loop, name="feed-hub-ws", daemon=True).start()
        log.info("feed hub: %s (dexes %s, clock %s)", self.source, ",".join(self.dexes), self.clock_coin)
        return self

    def stop(self):
        self._stop.set()

    # ------------------------------------------------------------ consumers
    def drain(self) -> list[dict]:
        with self.lock:
            q, self._queue = self._queue, []
        return q

    def fetch_mids(self) -> dict[str, float]:
        """Drop-in for statarb_live.fetch_mids: the shared snapshot; raises when it is stale."""
        with self.lock:
            age = self.now() - self.mids_ts if self.mids_ts else float("inf")
            if age > STALE_S:
                raise RuntimeError(f"shared mids stale ({age:.0f}s)")
            return dict(self.mids)

    def status(self, coins: list[str] | None = None) -> dict:
        t = self.now()
        with self.lock:
            px = {c: self.mids.get(c) for c in coins} if coins else None
        ws_live = self.ws_fresh()
        return dict(source=self.source,
                    kind="websocket" if ws_live else "rest", mids_src=self.mids_src,
                    ws=dict(enabled=self.use_ws, connected=self.ws_connected, msgs=self.ws_msgs, connects=self.ws_connects,
                            age_s=t - self.ws_ts if self.ws_ts else None, last_error=self.ws_last_error,
                            refused_for_s=max(0.0, self.ws_refused_until - t)),
                    mids_age_s=t - self.mids_ts if self.mids_ts else None,
                    clock_age_s=t - self.clock_ts if self.clock_ts else None, clock_coin=self.clock_coin,
                    clock_px=self.clock_px, polls=dict(self.polls), errors=dict(self.errors),
                    rate_limited=self.rate_limited, last_error=self.last_error, trades_counted=self.trades_counted,
                    weight_per_min=sum(w for _, w in self.weight_log), weight_limit=1200,
                    websockets=1 if self.ws_connected else 0, px=px)


_HUB: FeedHub | None = None


def shared() -> FeedHub:
    """The process-wide hub (created and started on first use)."""
    global _HUB
    if _HUB is None:
        _HUB = FeedHub().start()
    return _HUB
