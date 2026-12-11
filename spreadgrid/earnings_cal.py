"""Earnings calendar for paper book E (Live + earnings skip).

Source, in order: the public Nasdaq earnings calendar (no API key), then yfinance if Nasdaq is unreachable.
Results are cached for the NY trading day under state/earnings_cal.json. If the calendar cannot be read and
there is no usable cache, the book fails open (blocks no entries) and the dashboard card says so.

A name is blocked for new entries from `before` sessions before to `after` sessions after the event session.
After-close reports (hour >= 16) are assigned to the next session, matching the research overlay in
research/statarb_institutional.py (the ±1 session variant that was adopted as book E).
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
log = logging.getLogger("spreadgrid.earnings_cal")
ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "state" / "earnings_cal.json"
STALE_AFTER_DAYS = 7
LOOKBACK_DAYS, LOOKAHEAD_DAYS = 10, 21
# Live HOLIDAYS starts 2026-12-25; earnings windows also need earlier 2026 closings when walking sessions.
EXTRA_HOLIDAYS = {
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
    date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26),
}
SKIP_LEGS = {"QQQ", "TLT", "IEF", "SPY"}

try:
    from .statarb_live import HOLIDAYS as LIVE_HOLIDAYS
except Exception:  # noqa: BLE001
    LIVE_HOLIDAYS = set()

HOLIDAYS = set(LIVE_HOLIDAYS) | EXTRA_HOLIDAYS


def ny_today(now: datetime | None = None) -> date:
    return (now or datetime.now(tz=NY)).astimezone(NY).date()


def trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


def shift_session(d: date, n: int) -> date:
    step = 1 if n >= 0 else -1
    left = abs(n)
    while left:
        d += timedelta(days=step)
        if trading_day(d):
            left -= 1
    return d


def event_session(d: date, hour: int | None) -> date:
    """Session on which the report is first in the price: same day if before/during the close, next session if AMC."""
    if hour is not None and hour >= 16:
        return shift_session(d, 1)
    return d if trading_day(d) else shift_session(d, 1)


def window(d: date, hour: int | None, before: int = 1, after: int = 1) -> set[date]:
    ev = event_session(d, hour)
    out, cur = set(), shift_session(ev, -before)
    while cur <= shift_session(ev, after):
        if trading_day(cur):
            out.add(cur)
        cur += timedelta(days=1)
    return out


def _hour_of(time_s: str | None) -> int:
    t = (time_s or "").lower()
    if any(k in t for k in ("after", "amc", "time-after")):
        return 16
    if any(k in t for k in ("pre", "bmo", "time-pre", "before")):
        return 8
    return 9


# ------------------------------------------------------------------------------------------- fetchers
def fetch_nasdaq(start: date, end: date, get=None) -> dict[str, list[dict]]:
    """Public Nasdaq calendar, one weekday at a time. `get(url) -> parsed json` is injectable for tests."""
    import requests
    out: dict[str, list[dict]] = {}
    sess = None
    if get is None:
        sess = requests.Session()
        sess.headers.update({"User-Agent": "Mozilla/5.0 (compatible; SpreadGridPaper/1.0)", "Accept": "application/json"})

        def get(url, _s=sess):
            r = _s.get(url, timeout=8)
            r.raise_for_status()
            return r.json()

    d = start
    while d <= end:
        if d.weekday() < 5:
            body = get(f"https://api.nasdaq.com/api/calendar/earnings?date={d.isoformat()}")
            for row in (body.get("data") or {}).get("rows") or []:
                sym = (row.get("symbol") or "").strip().upper()
                if not sym:
                    continue
                out.setdefault(sym, []).append(dict(date=d.isoformat(), hour=_hour_of(row.get("time"))))
        d += timedelta(days=1)
    return out


def fetch_yfinance(tickers: list[str], start: date, end: date) -> dict[str, list[dict]]:
    """Fallback when Nasdaq is down. No API key; may be rate-limited, so this is best-effort."""
    import yfinance as yf
    out: dict[str, list[dict]] = {}
    for t in tickers:
        if t in SKIP_LEGS:
            continue
        try:
            cal = yf.Ticker(t).get_earnings_dates(limit=8)
        except Exception:  # noqa: BLE001
            continue
        if cal is None or cal.empty:
            continue
        for idx, row in cal.iterrows():
            ts = idx.tz_convert(NY) if getattr(idx, "tzinfo", None) else idx
            d = ts.date() if hasattr(ts, "date") else date.fromisoformat(str(ts)[:10])
            if d < start or d > end:
                continue
            hour = 16 if (getattr(ts, "hour", 0) or 0) >= 16 else 9
            out.setdefault(t, []).append(dict(date=d.isoformat(), hour=hour))
    return out


# ------------------------------------------------------------------------------------------- calendar
class Calendar:
    def __init__(self, path: Path | None = None, fetcher=None):
        self.path = Path(path or CACHE)
        self.fetcher = fetcher
        self.events: dict[str, list[dict]] = {}
        self.asof: str | None = None
        self.asof_day: str | None = None
        self.source: str | None = None
        self.error: str | None = None
        self.status: str = "unavailable"          # ok | stale | unavailable
        self._last_try = 0.0
        self._load()

    def _load(self):
        try:
            raw = json.loads(self.path.read_text())
        except Exception:  # noqa: BLE001
            return
        self.events = raw.get("events") or {}
        self.asof, self.asof_day = raw.get("asof"), raw.get("asof_day")
        self.source, self.error = raw.get("source"), raw.get("error")
        self._classify(ny_today())

    def _classify(self, today: date):
        if not self.events or not self.asof_day:
            self.status = "unavailable"
            return
        try:
            age = (today - date.fromisoformat(self.asof_day)).days
        except ValueError:
            self.status = "unavailable"
            return
        if age < 0:
            self.status = "ok"
        elif age == 0:
            self.status = "ok"
        elif age <= STALE_AFTER_DAYS:
            self.status = "stale"
        else:
            self.status = "unavailable"

    def _dump(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(asof=self.asof, asof_day=self.asof_day, source=self.source,
                                       error=self.error, events=self.events), indent=1))
        tmp.replace(self.path)

    def seed(self, events: dict, source: str = "test", day: date | None = None):
        """Test helper: install a known calendar without hitting the network."""
        today = day or ny_today()
        self.events = {k.upper(): list(v) for k, v in events.items()}
        self.asof = datetime.now(tz=NY).isoformat(timespec="seconds")
        self.asof_day, self.source, self.error = today.isoformat(), source, None
        self._classify(today)
        self._dump()

    def refresh(self, today: date | None = None, tickers: list[str] | None = None) -> bool:
        """Fetch and replace the cache. Returns True on a successful fetch. Never raises."""
        today = today or ny_today()
        if self.asof_day == today.isoformat() and self.events and self.status == "ok":
            return True
        start, end = today - timedelta(days=LOOKBACK_DAYS), today + timedelta(days=LOOKAHEAD_DAYS)
        try:
            if self.fetcher is not None:
                ev, src = self.fetcher(start, end, tickers or [])
            else:
                ev, src = _fetch(start, end, tickers or [])
            if not ev:
                raise RuntimeError("empty calendar")
            self.events = ev
            self.asof = datetime.now(tz=NY).isoformat(timespec="seconds")
            self.asof_day, self.source, self.error = today.isoformat(), src, None
            self._classify(today)
            self._dump()
            log.info("earnings calendar: %s, %d names, %d dates", src, len(ev), sum(len(v) for v in ev.values()))
            return True
        except Exception as ex:  # noqa: BLE001
            self.error = type(ex).__name__
            self._classify(today)
            if self.status == "unavailable" and self.events:
                # too old to trust: forget it so the book fails open
                self.events = {}
            log.warning("earnings calendar refresh failed (%s); status=%s", type(ex).__name__, self.status)
            return False

    def ensure(self, today: date | None = None, tickers: list[str] | None = None):
        today = today or ny_today()
        self._classify(today)
        if self.status == "ok" and self.asof_day == today.isoformat():
            return
        now = time.time()
        if self._last_try and now - self._last_try < 900:
            return
        self._last_try = now
        self.refresh(today, tickers)

    def blocked(self, ticker: str, on: date, before: int = 1, after: int = 1) -> str:
        """Empty string = not blocked (also the fail-open path). Otherwise a short reason for the card / blotter."""
        if self.status == "unavailable" or ticker in SKIP_LEGS:
            return ""
        for ev in self.events.get(ticker.upper(), []):
            try:
                d = date.fromisoformat(ev["date"])
            except Exception:  # noqa: BLE001
                continue
            if on in window(d, ev.get("hour"), before, after):
                hh = ev.get("hour")
                when = "AMC" if (hh or 0) >= 16 else ("BMO" if (hh or 0) < 9.5 else ev["date"])
                return f"earnings skip ({ticker} {when} {ev['date']}; ±1 session)"
        return ""

    def upcoming(self, ticker: str, on: date, ahead: int = 3) -> dict | None:
        """Next earnings report for a ticker whose price-impact session is from 1 session ago up to `ahead`
        sessions from `on` (display / manual-skip alerts; no trading effect). None if none or calendar unavailable."""
        if self.status == "unavailable" or ticker in SKIP_LEGS:
            return None
        lo, hi = shift_session(on, -1), shift_session(on, ahead)
        best = None
        for ev in self.events.get(ticker.upper(), []):
            try:
                d = date.fromisoformat(ev["date"])
            except Exception:  # noqa: BLE001
                continue
            es = event_session(d, ev.get("hour"))
            if not (lo <= es <= hi):
                continue
            hh = ev.get("hour")
            when = "after close" if (hh or 0) >= 16 else ("before open" if hh is not None and hh < 9.5 else "time n/a")
            n, cur = 0, on
            while cur < es:
                cur = shift_session(cur, 1); n += 1
            info = dict(ticker=ticker.upper(), date=ev["date"], when=when, impact_session=es.isoformat(),
                        sessions_away=n if es >= on else -1, in_skip_window=on in window(d, hh, 1, 1))
            if best is None or es < date.fromisoformat(best["impact_session"]):
                best = info
        return best

    def pair_block(self, a: str, b: str, on: date, before: int = 1, after: int = 1) -> str:
        return self.blocked(a, on, before, after) or self.blocked(b, on, before, after)

    def blocked_names(self, names: list[str], on: date, before: int = 1, after: int = 1) -> list[str]:
        return [t for t in names if self.blocked(t, on, before, after)]

    def status_payload(self, names: list[str] | None = None, on: date | None = None,
                       before: int = 1, after: int = 1) -> dict:
        on = on or ny_today()
        names = names or []
        return dict(status=self.status, asof=self.asof, asof_day=self.asof_day, source=self.source,
                    error=self.error, n_names=len(self.events),
                    n_dates=sum(len(v) for v in self.events.values()),
                    fail_open=self.status == "unavailable",
                    blocked_now=self.blocked_names(names, on, before, after),
                    note=("calendar unavailable: no earnings blocks (fail-open)" if self.status == "unavailable"
                          else ("using yesterday's calendar until today's fetch succeeds" if self.status == "stale"
                                else f"{self.source or 'calendar'} · skip ±1 session around earnings")))


def _fetch(start: date, end: date, tickers: list[str]) -> tuple[dict, str]:
    try:
        ev = fetch_nasdaq(start, end)
        if ev:
            return ev, "nasdaq"
    except Exception as ex:  # noqa: BLE001
        log.warning("Nasdaq earnings calendar failed (%s); trying yfinance", type(ex).__name__)
    ev = fetch_yfinance(tickers, start, end)
    if ev:
        return ev, "yfinance"
    raise RuntimeError("no earnings source reachable")


_CAL: Calendar | None = None


def get(path: Path | None = None) -> Calendar:
    global _CAL
    if _CAL is None or (path is not None and _CAL.path != Path(path)):
        _CAL = Calendar(path)
    return _CAL


def reset():
    """Tests: drop the process-wide singleton."""
    global _CAL
    _CAL = None
