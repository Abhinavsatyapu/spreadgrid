"""60-minute QQQ / TLT bars for the revert grid's filters (paper engine; TLT is analysis only, never traded).

Bars are the US regular-session hours (New York 09:00-16:00 hour buckets, Mon-Fri, 7 per day), like the
60m research data the filters were tested on. They are built from the live trade stream (last price in each
UTC hour) and seeded / back-filled from Hyperliquid's public 1h candles at start-up, so the filters work
right after a restart. Filters, known at the last completed bar (no look-ahead):
  bond_ok   QQQ and TLT moved opposite: correlation of the last 70 bar log returns < 0 (>= 35 returns)
  trend     EMA20 / EMA100 of QQQ closes - 1 (pandas ewm span, adjust=True, as in the research)
  n         count of completed bars since the series started (the time stop counts these)
"""
from __future__ import annotations

import json
import logging
import math
import time
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

log = logging.getLogger("spreadgrid.bars60")
NY = ZoneInfo("America/New_York")
H = 3_600_000
INFO = "https://api.hyperliquid.xyz/info"
CORR_N, CORR_MIN, EMA_F, EMA_S = 70, 35, 20, 100


def in_session(bucket_ms: int) -> bool:
    d = datetime.fromtimestamp(bucket_ms / 1000, timezone.utc).astimezone(NY)
    return d.weekday() < 5 and 9 <= d.hour <= 15


def fetch_candles(coin: str, start_ms: int, end_ms: int) -> dict[int, float]:
    body = json.dumps({"type": "candleSnapshot", "req": {"coin": coin, "interval": "1h", "startTime": int(start_ms),
                                                         "endTime": int(end_ms)}}).encode()
    req = urllib.request.Request(INFO, data=body, headers={"Content-Type": "application/json"})
    rows = json.loads(urllib.request.urlopen(req, timeout=30).read())
    return {int(r["t"]): float(r["c"]) for r in rows}


class Bars60:
    def __init__(self, fq: float = 1.0, fb: float = 1.0, keep: int = 400):
        self.fq, self.fb, self.keep = fq, fb, keep
        self.bars: list[list] = []          # [bucket_ms, qqq, tlt]
        self.n = 0                          # completed session bars ever (monotonic)
        self.cur = None; self.cq = math.nan; self.cb = math.nan
        self._f = None

    # live trades ------------------------------------------------------------------------------------
    def on_price(self, ts_ms: int, q: float | None = None, b: float | None = None):
        bucket = int(ts_ms) // H * H
        if self.cur is not None and bucket > self.cur:
            self._close(self.cur)
        if self.cur is None or bucket > self.cur:
            self.cur = bucket
        if q is not None and q > 0:
            self.cq = q
        if b is not None and b > 0:
            self.cb = b

    def _close(self, bucket):
        if in_session(bucket) and self.cq == self.cq and self.cb == self.cb and (not self.bars or bucket > self.bars[-1][0]):
            self.bars.append([bucket, self.cq, self.cb]); self.n += 1
            del self.bars[:-self.keep]
            self._f = None

    # history ----------------------------------------------------------------------------------------
    def backfill(self, now_ms: int | None = None, days: int = 35, fetch=fetch_candles):
        """Add completed session bars after the last one we have, from the public 1h candles."""
        now_ms = int(now_ms or time.time() * 1000)
        start = self.bars[-1][0] + H if self.bars else now_ms - days * 86_400_000
        last_done = now_ms // H * H - H                  # the current hour is not complete
        if start > last_done:
            return 0
        try:
            cq = fetch("xyz:XYZ100", start, now_ms); cb = fetch("xyz:TLT", start, now_ms)
        except Exception as e:  # noqa: BLE001  (no history: filters stay unknown -> conservative)
            log.warning("60m back-fill failed: %r", e); return 0
        add, lb = 0, math.nan
        for t in sorted(cq):
            if t in cb:
                lb = cb[t]
            if t < start or t > last_done or not in_session(t) or lb != lb:
                continue
            self.bars.append([t, cq[t] * self.fq, lb * self.fb]); self.n += 1; add += 1
        del self.bars[:-self.keep]
        self._f = None
        log.info("60m bars: back-filled %d session bars (%d held)", add, len(self.bars))
        return add

    # filters ----------------------------------------------------------------------------------------
    def filters(self) -> dict:
        if self._f is not None:
            return self._f
        f = {"n": self.n, "bars": len(self.bars), "last_bar": None, "bond_ok": None, "corr70": None, "trend": None}
        if self.bars:
            f["last_bar"] = datetime.fromtimestamp(self.bars[-1][0] / 1000, timezone.utc).isoformat(timespec="minutes")
            q = [b[1] for b in self.bars]; tl = [b[2] for b in self.bars]
            rq = [math.log(q[i] / q[i - 1]) for i in range(1, len(q))][-CORR_N:]
            rb = [math.log(tl[i] / tl[i - 1]) for i in range(1, len(tl))][-CORR_N:]
            if len(rq) >= CORR_MIN:
                c = _corr(rq, rb)
                f["corr70"] = c
                f["bond_ok"] = None if c is None else bool(c < 0)
            if len(q) >= 2:
                f["trend"] = _ema(q, EMA_F) / _ema(q, EMA_S) - 1.0
        self._f = f
        return f

    def state(self):
        return {"bars": self.bars, "n": self.n}

    def restore(self, st):
        if st:
            self.bars = [list(b) for b in st.get("bars", [])][-self.keep:]
            self.n = int(st.get("n", len(self.bars)))
            self._f = None


def _ema(x, span):
    """pandas ewm(span, adjust=True).mean() last value."""
    a = 2.0 / (span + 1.0)
    num = den = 0.0
    w = 1.0
    for v in reversed(x):
        num += w * v; den += w; w *= (1 - a)
    return num / den


def _corr(a, b):
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a); vb = sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)
