"""Stat-arb v2 PAPER execution engine (separate from the QQQ pair grid; own journal state/statarb_paper.db).

Pipeline (one process, restart-safe):
  quotes     Hyperliquid public REST allMids (xyz + para dexes) polled every POLL_S seconds; perp price x
             data/ticks/factors.json factor = stock-equivalent price. No keys, no signing.
  bars       60m US regular-session bars, closes at 10:30 .. 15:30 and 16:00 ET (labels 09:30 .. 15:30, as the
             research data), seeded from data/intraday/close_60m.csv.gz and back-filled from public 30m candles.
  signals    on every bar close, per pair, EXACTLY the backtest functions (spreadgrid/statarb2.py): beta_t,
             z_t, OU half-life, bond filter; between bars a provisional z_live is shown with the latest prices.
  decisions  exits first (z back / z stop / time stop), then entries largest |z| first under max_open;
             $ catastrophe stop and the daily-loss kill are checked on every quote poll (24/7).
  orders     intent -> RiskManager.pre_trade -> Broker.submit -> fills -> position book; every state change is
             an event row in the journal (order NEW/RISK_REJECTED/SUBMITTED/FILLED/REJECTED, fill, close).
  broker     PaperBroker (mid +/- slippage, taker fee). HyperliquidBroker is a STUB that refuses to trade:
             live trading needs a wallet key and your explicit go-ahead (config enabled_live stays false).
  recon      every bar: positions rebuilt from the fill log vs the in-memory book; any mismatch -> kill switch.
  state      kv 'sa_state' after every change; on restart positions, cool-downs and counters are restored.

    python -m spreadgrid statarb-live [--db state/statarb_paper.db]
"""
from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
import time
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from . import statarb2 as S
from . import statarb_ml as ML
from . import statarb_scan as SC

log = logging.getLogger("spreadgrid.statarb_live")
ROOT = Path(__file__).resolve().parents[1]
RULES_PATH = ROOT / "config/statarb_rules.json"
INFO = "https://api.hyperliquid.xyz/info"
NY = ZoneInfo("America/New_York")
QQQ_COIN, TLT_COIN = "xyz:XYZ100", "xyz:TLT"
POLL_S = 0.25         # engine loop: prices, bar closes and $ stops 4x a second (prices are websocket-pushed)
HEAVY_S = 5.0         # dashboard snapshot, live scanner z and shadow publish (CPU-heavier) every 5 s
KEEP_BARS = 2500
CLOSES = [(10, 30), (11, 30), (12, 30), (13, 30), (14, 30), (15, 30), (16, 0)]
HOLIDAYS = {date(2026, 12, 25), date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26),
            date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25),
            date(2027, 12, 24)}
EARLY = {date(2026, 11, 27): (13, 0), date(2026, 12, 24): (13, 0), date(2027, 11, 26): (13, 0)}   # 13:00 ET closes


# ----------------------------------------------------------------------------------------- calendar
def trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


def closes_on(d: date) -> list[datetime]:
    if not trading_day(d):
        return []
    cl = CLOSES if d not in EARLY else [c for c in CLOSES if c < EARLY[d]] + [EARLY[d]]
    return [datetime(d.year, d.month, d.day, h, m, tzinfo=NY) for h, m in cl]


def label_of(close: datetime) -> datetime:
    """Bar label = bar start, as in the research data (the half-hour last bar: 16:00 close -> 15:30 label)."""
    return close - timedelta(minutes=30 if close.minute == 0 else 60)


def last_close(now: datetime) -> datetime | None:
    n = now.astimezone(NY)
    for k in range(0, 10):
        d = n.date() - timedelta(days=k)
        cs = [c for c in closes_on(d) if c <= n]
        if cs:
            return cs[-1]
    return None


def closes30_on(d: date) -> list[datetime]:
    """Regular-session 30m bar closes: 10:00, 10:30, ... through the session close (16:00 ET, or the early close)."""
    if not trading_day(d):
        return []
    end = EARLY.get(d, (16, 0))
    endm = end[0] * 60 + end[1]
    out, t = [], 10 * 60
    while t <= endm:
        out.append(datetime(d.year, d.month, d.day, t // 60, t % 60, tzinfo=NY))
        t += 30
    return out


def label30(close: datetime) -> datetime:
    return close - timedelta(minutes=30)


def last_close30(now: datetime) -> datetime | None:
    n = now.astimezone(NY)
    for k in range(0, 10):
        d = n.date() - timedelta(days=k)
        cs = [c for c in closes30_on(d) if c <= n]
        if cs:
            return cs[-1]
    return None


def next_close(now: datetime) -> datetime:
    n = now.astimezone(NY)
    for k in range(0, 10):
        d = n.date() + timedelta(days=k)
        cs = [c for c in closes_on(d) if c > n]
        if cs:
            return cs[0]
    raise RuntimeError("no session in 10 days")


def in_session(now: datetime) -> bool:
    n = now.astimezone(NY)
    end = EARLY.get(n.date(), (16, 0))
    return trading_day(n.date()) and (9, 30) <= (n.hour, n.minute) < end


# ----------------------------------------------------------------------------------------- market data
def _post(body, timeout=10):
    req = urllib.request.Request(INFO, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


QUOTE_DEXES = tuple(d for d in os.environ.get("SG_QUOTE_DEXES", "xyz,para,io").split(",") if d)
LIQ_STRICT = dict(vlm=1e6, oi=5e5, impact_bp=10.0, depth25=25e3, depth10=5e3)   # book D gate (research/statarb_expand.py)


def liq_grade(L: dict) -> str:
    """'ok' passes the strict both-leg gate, 'thin' passes the live gate only, 'illiquid' fails it, '?' no data."""
    if not L or not L.get("vlm"):
        return "?"
    sp = L.get("spread_bp")
    live_ok = L["vlm"] >= 3e5 and (sp is None or not math.isfinite(sp) or sp <= 20)
    g = LIQ_STRICT
    strict = (L["vlm"] >= g["vlm"] and (L.get("oi_usd") or 0) >= g["oi"] and sp is not None and math.isfinite(sp)
              and sp <= g["impact_bp"] and (L.get("depth25") or 0) >= g["depth25"] and (L.get("depth10") or 0) >= g["depth10"])
    return "ok" if strict else ("thin" if live_ok else "illiquid")


ALERT_LEVELS = (1.5, 2.0)          # live-z alert levels for scanner candidates (|z| crossing upward)


def fetch_mids(dexes=QUOTE_DEXES) -> dict[str, float]:
    out = {}
    for d in dexes:
        for k, v in _post({"type": "allMids", "dex": d}).items():
            try:
                out[k] = float(v)
            except (TypeError, ValueError):
                pass
    return out


def fetch_candles30(coin: str, start_ms: int, end_ms: int) -> dict[int, float]:
    rows = _post({"type": "candleSnapshot", "req": {"coin": coin, "interval": "30m", "startTime": int(start_ms),
                                                    "endTime": int(end_ms)}}, timeout=30)
    return {int(r["t"]): float(r["c"]) for r in rows}


class BarStore:
    """Common 60m session bars for all symbols (stock-equivalent prices). bars: list of (label_iso, {sym: px})."""

    def __init__(self, syms: list[str], keep: int = KEEP_BARS):
        self.syms, self.keep = syms, keep
        self.labels: list[str] = []
        self.px: dict[str, list[float]] = {s: [] for s in syms}

    def add(self, label_iso: str, prices: dict[str, float]) -> bool:
        if self.labels and label_iso <= self.labels[-1]:
            return False
        self.labels.append(label_iso)
        for s in self.syms:
            v = prices.get(s)
            self.px[s].append(float(v) if v is not None and v > 0 and math.isfinite(v) else math.nan)
        if len(self.labels) > self.keep:
            cut = len(self.labels) - self.keep
            self.labels = self.labels[cut:]
            for s in self.syms:
                self.px[s] = self.px[s][cut:]
        return True

    def arr(self, s) -> np.ndarray:
        a = np.array(self.px[s], float)
        # forward fill (limit 3 as the research)
        last, gap = math.nan, 0
        for i in range(len(a)):
            if math.isfinite(a[i]):
                last, gap = a[i], 0
            elif gap < 3:
                a[i] = last; gap += 1
        return a

    def seed_csv(self, path: Path) -> int:
        import pandas as pd
        if not path.exists():
            return 0
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        cols = [s for s in self.syms if s in df.columns]
        df = df[cols].iloc[-self.keep:]
        for ts, row in df.iterrows():
            self.add(ts.tz_convert("UTC").isoformat(), {c: row[c] for c in cols})
        return len(df)

    def backfill(self, coins: dict[str, str], factors: dict[str, float], now: datetime | None = None,
                 fetch=fetch_candles30, days: int = 100) -> int:
        """Append completed session bars after the last label from public 30m candles (close of the
        30m candle that ends at the bar close)."""
        now = now or datetime.now(timezone.utc)
        lc = last_close(now)
        if lc is None:
            return 0
        start = datetime.fromisoformat(self.labels[-1]) + timedelta(minutes=30) if self.labels else now - timedelta(days=days)
        start = max(start, now - timedelta(days=days))
        closes = []
        d = start.astimezone(NY).date()
        while d <= lc.date():
            closes += [c for c in closes_on(d) if label_of(c).astimezone(timezone.utc) > start.astimezone(timezone.utc)
                       and c <= lc and (not self.labels or label_of(c).astimezone(timezone.utc).isoformat() > self.labels[-1])]
            d += timedelta(days=1)
        if not closes:
            return 0
        s_ms = int((closes[0] - timedelta(hours=2)).timestamp() * 1000)
        e_ms = int(lc.timestamp() * 1000) + 1
        got = {}
        for i, (sym, coin) in enumerate(coins.items()):
            if i and fetch is fetch_candles30:
                time.sleep(float(os.environ.get("SG_BACKFILL_PACE_S", "0.6")))   # public API weight budget
            try:
                got[sym] = fetch(coin, s_ms, e_ms)
            except Exception as e:  # noqa: BLE001
                log.warning("backfill %s failed: %r", coin, e)
                got[sym] = {}
        n = 0
        for c in closes:
            key = int((c - timedelta(minutes=30)).timestamp() * 1000)
            px = {s: got[s][key] * factors.get(s, 1.0) for s in got if key in got[s]}
            if len(px) >= max(2, len(coins) // 2) and self.add(label_of(c).astimezone(timezone.utc).isoformat(), px):
                n += 1
        return n


    def fill_gaps(self, coins: dict[str, str], factors: dict[str, float], fetch=fetch_candles30,
                  lookback: int = 300, now: datetime | None = None) -> int:
        """Fill missing prices of the last `lookback` bars from 30m candles (symbols added to the universe
        after those bars were journaled). Only NaN slots are written; existing prices are never changed."""
        if not self.labels:
            return 0
        lab = self.labels[-lookback:]
        off = len(self.labels) - len(lab)
        miss = {s: [i for i, v in enumerate(self.px[s][off:]) if not math.isfinite(v)] for s in coins if s in self.px}
        miss = {s: ix for s, ix in miss.items() if ix}
        if not miss:
            return 0
        first = datetime.fromisoformat(lab[min(ix[0] for ix in miss.values())])
        close_of = {}
        d = first.astimezone(NY).date()
        end = (now or datetime.now(timezone.utc)).astimezone(NY).date()
        while d <= end:
            for c in closes_on(d):
                close_of[label_of(c).astimezone(timezone.utc).isoformat()] = c
            d += timedelta(days=1)
        s_ms = int((first - timedelta(hours=3)).timestamp() * 1000)
        e_ms = int((now or datetime.now(timezone.utc)).timestamp() * 1000)
        n = 0
        for j, (sym, ix) in enumerate(miss.items()):
            if j and fetch is fetch_candles30:
                time.sleep(float(os.environ.get("SG_BACKFILL_PACE_S", "0.6")))
            try:
                got = fetch(coins[sym], s_ms, e_ms)
            except Exception as e:  # noqa: BLE001
                log.warning("gap fill %s failed: %r", sym, e)
                continue
            for i in ix:
                c = close_of.get(lab[i])
                v = got.get(int((c - timedelta(minutes=30)).timestamp() * 1000)) if c else None
                if v:
                    self.px[sym][off + i] = v * factors.get(sym, 1.0)
                    n += 1
        return n


# ----------------------------------------------------------------------------------------- orders / broker
@dataclass
class Leg:
    sym: str
    coin: str
    qty: float            # signed: + buy, - sell


@dataclass
class Order:
    id: int
    ts: str
    pair: str
    intent: str           # open_long | open_short | close
    reason: str
    legs: list
    z: float | None = None
    state: str = "NEW"    # NEW -> RISK_REJECTED | SUBMITTED -> FILLED | REJECTED
    note: str = ""


@dataclass
class Fill:
    order_id: int
    pair: str
    sym: str
    coin: str
    qty: float
    px: float
    mid: float
    fee: float
    slip_bps: float
    ts: str


class Broker(ABC):
    """Execution venue interface. submit() returns the fills of every leg or raises BrokerReject."""
    name = "abstract"
    live = False

    @abstractmethod
    def submit(self, order: Order, mids: dict[str, float]) -> list[Fill]: ...


class BrokerReject(Exception):
    pass


class PaperBroker(Broker):
    """Simulated taker fills: each leg at mid +/- slippage (adverse), taker fee on notional. Both legs fill
    together (no legging risk in paper; a live broker must handle partial fills and leg-out)."""
    name = "paper"

    def __init__(self, taker_bps=4.5, slip_bps=3.0):
        self.taker, self.slip = taker_bps * 1e-4, slip_bps * 1e-4

    def submit(self, order: Order, mids: dict[str, float]) -> list[Fill]:
        fills = []
        for lg in order.legs:
            m = mids.get(lg["sym"])
            if not m or not math.isfinite(m) or m <= 0:
                raise BrokerReject(f"no quote for {lg['sym']}")
            px = m * (1 + self.slip) if lg["qty"] > 0 else m * (1 - self.slip)
            fills.append(Fill(order.id, order.pair, lg["sym"], lg["coin"], lg["qty"], px, m,
                              abs(lg["qty"]) * px * self.taker, self.slip * 1e4, _now()))
        return fills


class HyperliquidBroker(Broker):
    """STUB for future live trading. Deliberately refuses every order: it needs a wallet/API key and your
    explicit go-ahead, and config enabled_live must be true. Nothing here signs or sends anything."""
    name = "hyperliquid"
    live = True

    def __init__(self, *a, **k):
        self.enabled = False

    def submit(self, order: Order, mids: dict[str, float]) -> list[Fill]:
        raise BrokerReject("live broker disabled (paper only; no keys configured)")


# ----------------------------------------------------------------------------------------- positions
@dataclass
class PairBook:
    key: str
    a: str
    b: str
    coin_a: str
    coin_b: str
    p: dict
    enabled: bool = True
    side: int = 0
    qa: float = 0.0
    qb: float = 0.0
    entry_a: float = 0.0
    entry_b: float = 0.0
    entry_ts: str = ""
    entry_bar: int = 0
    entry_z: float = 0.0
    tmax: int = 0
    hl: float = math.nan
    armed: int = 0
    cool: bool = False
    realized: float = 0.0
    fees: float = 0.0
    funding: float = 0.0       # accrued on the open position (negative = paid)
    open_fee: float = 0.0
    funding_total: float = 0.0
    trades: int = 0
    wins: int = 0
    last_z: float = math.nan
    last_beta: float = math.nan
    last_spread: float = math.nan
    allow: bool = True
    block: str = ""
    coint_p: float = math.nan
    hurst: float = math.nan
    status: str = "core"       # core | active (scanner) | retired (scanner; open trades still managed)
    sizing: str = "shares"     # shares (1:1 vs QQQ) | dollar (stock-vs-stock, $500 + $500)
    ml_p: float = math.nan
    ml_note: str = ""
    hl_now: float = math.nan   # half-life at the last bar regardless of position (read by the shadow books)

    def upnl(self, pa, pb) -> float:
        if not self.side:
            return 0.0
        return self.qa * (pa - self.entry_a) + self.qb * (pb - self.entry_b) + self.funding

    def gross(self, pa, pb) -> float:
        return abs(self.qa) * pa + abs(self.qb) * pb if self.side else 0.0

    def state(self) -> dict:
        d = asdict(self)
        d.pop("hl_now", None)          # display/shadow helper only: keep the live journal's state unchanged
        return d


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ----------------------------------------------------------------------------------------- journal
class Journal:
    """Same 4-table layout as the grid journal (so persist.GridPgMirror can mirror it with ns=statarb_paper):
    trades = event log (orders, fills, closes, risk, recon), equity, bars, kv."""

    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY, ts TEXT, data TEXT);
            CREATE TABLE IF NOT EXISTS equity(ts TEXT, book TEXT, equity REAL);
            CREATE TABLE IF NOT EXISTS bars(ts TEXT PRIMARY KEY, data TEXT);
            CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);""")
        self.lock = threading.Lock()

    def event(self, kind: str, **data) -> int:
        data = {"type": kind, **data}
        with self.lock:
            cur = self.db.execute("INSERT INTO trades(ts, data) VALUES(?,?)", (data.get("ts") or _now(), json.dumps(_clean(data))))
            self.db.commit()
            return cur.lastrowid

    def kv(self, k, v=None):
        with self.lock:
            if v is None:
                r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
                return json.loads(r[0]) if r else None
            self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(_clean(v))))
            self.db.commit()

    def fills(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"fill\"%'").fetchall()
        return [json.loads(r[0]) for r in rows]

    def max_order_id(self) -> int:
        with self.lock:
            rows = self.db.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"order\"%' ORDER BY id DESC LIMIT 1").fetchall()
        return int(json.loads(rows[0][0]).get("id", 0)) if rows else 0


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (float, np.floating)):
        return None if not math.isfinite(float(o)) else round(float(o), 6)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return o


# ----------------------------------------------------------------------------------------- risk
class RiskManager:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.kill = False
        self.kill_reason = ""
        self.halt_day = ""        # NY date on which the daily-loss kill fired (entries blocked that day)

    def status(self, eng) -> dict:
        return dict(kill=self.kill, kill_reason=self.kill_reason, halt_day=self.halt_day, **self.cfg,
                    open_pairs=eng.open_count(), gross=round(eng.gross(), 2), day_pnl=round(eng.day_pnl(), 2))

    def pre_trade(self, eng, order: Order, mids: dict) -> str | None:
        """None = OK, else the rejection reason. Closing orders are only blocked by missing quotes."""
        for lg in order.legs:
            if lg["sym"] not in mids:
                return f"no quote {lg['sym']}"
        if eng.stale():
            return f"stale quotes ({eng.quote_age():.0f}s > {self.cfg['stale_s']}s)"
        if order.intent == "close":
            return None
        if self.kill:
            return f"kill switch on ({self.kill_reason})"
        if self.halt_day and self.halt_day == eng.ny_day():
            return "daily loss limit hit today"
        if eng.open_count() >= self.cfg["max_open"]:
            return f"max open pairs {self.cfg['max_open']}"
        add = sum(abs(lg["qty"]) * mids[lg["sym"]] for lg in order.legs)
        if eng.gross() + add > self.cfg["max_gross"]:
            return f"max gross ${self.cfg['max_gross']:.0f}"
        for lg in order.legs:          # bar-close price vs current quote: refuse a fill far from the signal
            ref = eng.bar_px.get(lg["sym"])
            if ref and abs(mids[lg["sym"]] / ref - 1) * 1e4 > self.cfg["max_slip_bps"] * 4:
                return f"{lg['sym']} moved {abs(mids[lg['sym']] / ref - 1) * 1e4:.0f}bp since the bar close"
        return None


# ----------------------------------------------------------------------------------------- engine
class StatArbEngine:
    def __init__(self, db: str, rules: dict | None = None, broker: Broker | None = None, factors: dict | None = None,
                 fetch_mids_fn=fetch_mids, fetch_candles_fn=fetch_candles30, seed_csv: Path | None = None):
        self.rules = rules or json.load(open(RULES_PATH))
        if self.rules.get("enabled_live"):
            raise SystemExit("statarb_rules.json enabled_live=true is not allowed: paper engine only")
        self.j = Journal(db)
        c = self.rules["costs"]
        self.broker = broker or PaperBroker(c["taker_bps"], c["slip_bps"])
        if self.broker.live:
            raise SystemExit("live broker refused: paper only")
        self.risk = RiskManager(dict(self.rules["risk"]))
        self.fac = factors if factors is not None else json.load(open(ROOT / "data/ticks/factors.json"))["factors"]
        self.fetch_mids, self.fetch_candles = fetch_mids_fn, fetch_candles_fn
        self.books: dict[str, PairBook] = {}
        for p in self.rules["pairs"]:
            k = f"{p['a']}/{p['b']}"
            self.books[k] = PairBook(k, p["a"], p["b"], p["coin_a"], p["coin_b"], p, enabled=p.get("enabled", True),
                                     sizing=self.rules.get("sizing", "shares") if p["b"] == "QQQ" else "dollar")
        self.core = set(self.books)
        self.coins = {"QQQ": QQQ_COIN, "TLT": TLT_COIN}
        for b in self.books.values():
            self.coins[b.a] = b.coin_a
            self.coins[b.b] = b.coin_b
        # scanner universe: every US-stock perp in the universe map (liquidity is checked at each scan)
        sc = self.rules.get("scanner", {})
        self.scan_on = bool(sc.get("enabled", True))
        self.live_entries = str(sc.get("live_entries") or "all").lower()  # "core" = Live opens core pairs only; scanner still runs
        self.scan_rules = {**SC.RULES, **{k: v for k, v in sc.items() if k in SC.RULES}}
        self.scan_liq = dict(min_vlm=float(sc.get("min_day_ntl_vlm", 1e6)), max_spread_bp=float(sc.get("max_impact_spread_bp", 20)))
        if self.scan_on:
            try:
                umap = json.load(open(ROOT / "config/perp_universe.json"))["map"]
            except Exception:  # noqa: BLE001
                umap = {}
            excl = SC.EXCLUDE - SC.ETF_OK if sc.get("include_etfs") else SC.EXCLUDE
            for t, c in umap.items():
                if t not in excl and isinstance(c, str) and c.split(":")[0] in QUOTE_DEXES:
                    self.coins.setdefault(t, c)
        # extra pairs (statarb_rules.json extra_pairs): signals only, for shadow book G. Live never opens them.
        self.extra: set[str] = set()
        for p in self.rules.get("extra_pairs") or []:
            k = f"{p['a']}/{p['b']}"
            if k in self.books:
                continue
            self.coins.setdefault(p["a"], p.get("coin_a") or p["a"])
            self.books[k] = self._new_book(p["a"], p["b"], "extra")
            self.extra.add(k)
        self.scan: dict = {"asof": None, "ranked": [], "log": [], "active": {}}
        self.alerts: list[dict] = []           # live-z alerts on scanner candidates (newest last)
        self._alert_lvl: dict[str, float] = {}  # key -> highest level currently crossed (re-armed below level - 0.25)
        self.cand_live: list[dict] = []
        self.liq: dict[str, dict] = {}
        self.liq_ts = 0.0
        self.model = ML.MetaModel.load()
        self.model_mtime = self._model_mtime()
        self.ml_log: list[dict] = []
        self._ml_ctx: dict = {}
        self.bars = BarStore(sorted(self.coins))
        self.seed_csv = seed_csv if seed_csv is not None else ROOT / "data/intraday/close_60m.csv.gz"
        self.mids: dict[str, float] = {}
        self.mid_ts = 0.0
        self.mid_changed: dict[str, float] = {}
        self.bar_px: dict[str, float] = {}
        self.bar_count = 0
        self.last_close_iso = ""
        self.oid = 0
        self.day_start_equity = 0.0
        self.day = ""
        self.live_z: dict[str, list] = {}
        self.polls = 0
        self.poll_errors = 0
        self.t0 = time.time()
        self.last_recon: dict = {}
        self.bond_corr = math.nan
        self.recent: list[dict] = []
        self.skip: set[str] = set()    # tickers the operator skipped from the dashboard (Live: no new entries)
        self.shadows: list = []        # PAPER shadow books (spreadgrid/statarb_shadow.py); never touch this book

    # ---------------------------------------------------------------- state
    def save(self):
        self.j.kv("sa_state", {"asof": _now(), "bar_count": self.bar_count, "last_close": self.last_close_iso,
                               "oid": self.oid, "day": self.day, "day_start_equity": self.day_start_equity,
                               "risk": {"kill": self.risk.kill, "kill_reason": self.risk.kill_reason,
                                        "halt_day": self.risk.halt_day},
                               "skip": sorted(self.skip),
                               "books": {k: b.state() for k, b in self.books.items()},
                               "scan": {"active": self.scan["active"], "log": self.scan["log"][-50:]}})

    def restore(self) -> bool:
        st = self.j.kv("sa_state")
        # bars: journal first (what the engine saw), then the research seed for anything older
        with self.j.lock:
            rows = self.j.db.execute("SELECT ts, data FROM bars ORDER BY ts").fetchall()
        if len(rows) < 600:
            self.bars.seed_csv(self.seed_csv)
        for ts, d in rows:
            self.bars.add(ts, json.loads(d).get("px", {}))
        self.oid = max(self.j.max_order_id(), (st or {}).get("oid", 0))
        if not st:
            return False
        self.bar_count = st.get("bar_count", 0)
        self.last_close_iso = st.get("last_close", "")
        self.day, self.day_start_equity = st.get("day", ""), st.get("day_start_equity", 0.0)
        r = st.get("risk", {})
        self.risk.kill, self.risk.kill_reason, self.risk.halt_day = r.get("kill", False), r.get("kill_reason", ""), r.get("halt_day", "")
        self.skip = set(st.get("skip") or [])
        sc = st.get("scan") or {}
        self.scan["active"], self.scan["log"] = sc.get("active", {}), sc.get("log", [])
        for k, d in st.get("books", {}).items():
            if k not in self.books and d.get("status") in ("active", "retired") and d.get("a") in self.coins and d.get("b") in self.coins:
                self.books[k] = self._new_book(d["a"], d["b"], d.get("status", "retired"))
            if k in self.books:
                b = self.books[k]
                for f in ("side", "qa", "qb", "entry_a", "entry_b", "entry_ts", "entry_bar", "entry_z", "tmax", "hl",
                          "armed", "cool", "realized", "fees", "funding", "open_fee", "funding_total", "trades", "wins",
                          "coint_p", "hurst") + (("status",) if k not in self.core else ()):
                    if f in d and d[f] is not None:
                        setattr(b, f, d[f])
                if k in self.extra and b.status == "retired":
                    b.status = "extra"
            elif d.get("side"):
                log.error("restored position for %s which is no longer configured: kill switch", k)
                self.risk.kill, self.risk.kill_reason = True, f"orphan position {k}"
        log.info("restored: %d open pairs, bar %d, last close %s", self.open_count(), self.bar_count, self.last_close_iso)
        return True

    def _new_book(self, a, b, status="active") -> PairBook:
        rule = dict(self.rules.get("scanner_rule") or {kk: self.rules["pairs"][0][kk] for kk in
                    ("beta", "L", "z_in", "z_out", "z_stop", "filt", "tk", "entry")})
        rule.update(a=a, b=b, coin_a=self.coins[a], coin_b=self.coins[b])
        return PairBook(f"{a}/{b}", a, b, self.coins[a], self.coins[b], rule, status=status,
                        sizing=self.rules.get("sizing", "shares") if b == "QQQ" else "dollar")

    def _model_mtime(self):
        f = ML.MODEL_DIR / "current.json"
        return f.stat().st_mtime if f.exists() else None

    # ---------------------------------------------------------------- scanner
    def refresh_liquidity(self, force=False):
        if not force and time.time() - self.liq_ts < 3600:
            return
        try:
            for dex in QUOTE_DEXES:               # one metaAndAssetCtxs per dex per hour (weight 20 each)
                meta, ctx = _post({"type": "metaAndAssetCtxs", "dex": dex})
                for u, c in zip(meta["universe"], ctx):
                    ip = c.get("impactPxs") or []
                    mid = float(c.get("midPx") or c.get("markPx") or 0)
                    sp = (float(ip[1]) - float(ip[0])) / mid * 1e4 if len(ip) == 2 and mid > 0 else math.nan
                    old = self.liq.get(u["name"]) or {}
                    self.liq[u["name"]] = dict(vlm=float(c.get("dayNtlVlm") or 0), spread_bp=sp,
                                               oi_usd=float(c.get("openInterest") or 0) * mid,
                                               **{k: old[k] for k in ("depth10", "depth25", "touch_bp", "depth_ts") if k in old})
            self.liq_ts = time.time()
        except Exception as e:  # noqa: BLE001
            log.warning("liquidity refresh failed: %r", e)

    def liquid(self, sym) -> bool:
        if sym == "QQQ":
            return True
        L = self.liq.get(self.coins.get(sym, ""))
        if not L:
            return False
        sp = L["spread_bp"]
        return L["vlm"] >= self.scan_liq["min_vlm"] and (not math.isfinite(sp) or sp <= self.scan_liq["max_spread_bp"])

    def refresh_depth(self, pause_s: float = 0.5):
        """Order-book depth near the touch for every quoted coin (l2Book, weight 2 each, about 160 weight per
        pass). Runs in its own thread once an hour; display and book-D gating only (the live gate is unchanged)."""
        for s, coin in list(self.coins.items()):
            if s == "TLT":
                continue
            try:
                bk = _post({"type": "l2Book", "coin": coin})
                bids, asks = bk["levels"]
                if not bids or not asks:
                    continue
                bb, ba = float(bids[0]["px"]), float(asks[0]["px"])
                m = (bb + ba) / 2
                dep = lambda side, lim: sum(float(x["px"]) * float(x["sz"]) for x in side  # noqa: E731
                                            if abs(float(x["px"]) / m - 1) * 1e4 <= lim)
                L = self.liq.setdefault(coin, dict(vlm=0.0, spread_bp=math.nan))
                L.update(depth10=min(dep(bids, 10), dep(asks, 10)), depth25=min(dep(bids, 25), dep(asks, 25)),
                         touch_bp=(ba - bb) / m * 1e4, depth_ts=time.time())
            except Exception as e:  # noqa: BLE001
                log.debug("depth %s: %r", coin, e)
            time.sleep(pause_s)

    def _depth_loop(self):
        while True:
            try:
                self.refresh_depth()
            except Exception as e:  # noqa: BLE001
                log.warning("depth refresh failed: %r", e)
            time.sleep(3600)

    def pair_liq(self, b) -> dict:
        """Both legs' liquidity for a pair: the worse leg sets every number and the grade."""
        legs = [self.liq.get(b.coin_a) or {}, self.liq.get(b.coin_b) or {}]

        def worst(k, fn):
            v = [x[k] for x in legs if isinstance(x.get(k), (int, float)) and math.isfinite(x[k])]
            return fn(v) if v else None
        out = dict(vlm=worst("vlm", min) or 0.0, spread_bp=worst("spread_bp", max), oi_usd=worst("oi_usd", min),
                   depth10=worst("depth10", min), depth25=worst("depth25", min), touch_bp=worst("touch_bp", max))
        out["grade"] = liq_grade(out)
        return out

    def run_scan(self):
        """Re-score every liquid pair on the trailing window and update the active scanner set."""
        if not self.scan_on:
            return
        t0 = time.time()
        self.refresh_liquidity()
        w = self.scan_rules["win"]
        syms = [s for s in self.coins if s != "TLT" and self.liquid(s)]
        self.scan["n_liquid"] = len(syms)
        lp = {s: np.log(self.bars.arr(s)[-w:]) for s in syms}
        lp = {s: v for s, v in lp.items() if len(v) == w}
        scores = SC.scan(lp, self.scan_rules)
        active = {k: dict(v) for k, v in self.scan["active"].items()}
        for k in self.core:
            a, b = k.split("/")
            active[k] = dict(a=a, b=b, core=True)
        active, added, retired = SC.update_active(active, scores, lp, self.core, self.scan_rules)
        ts = _now()
        for k in added:
            a, b = k.split("/")
            if k not in self.books:
                self.books[k] = self._new_book(a, b, "active")
            elif self.books[k].status in ("retired", "extra"):
                self.books[k].status = "active"
            self.scan["log"].append(dict(ts=ts, action="added", key=k, **{kk: scores[k].get(kk) for kk in ("p", "hl", "hurst", "corr", "score")}))
            self.j.event("scan", ts=ts, action="added", key=k, stats=scores.get(k))
        for r in retired:
            k = r["key"]
            if k in self.books:
                self.books[k].status = "extra" if k in self.extra else "retired"
            self.scan["log"].append(dict(ts=ts, action="retired", key=k, **{kk: r.get(kk) for kk in ("p", "hl", "hurst", "corr")},
                                         note="open trade kept to its exit" if k in self.books and self.books[k].side else ""))
            self.j.event("scan", ts=ts, action="retired", key=k, stats=r)
        self.scan["log"] = self.scan["log"][-200:]
        self.scan["active"] = {k: v for k, v in active.items() if k not in self.core}
        ranked = sorted(scores.values(), key=lambda v: -v["score"])[:60]
        for r in ranked:
            k = SC.key(r["a"], r["b"])
            r["key"] = k
            r["status"] = "core" if k in self.core else ("active" if k in self.scan["active"] else
                          ("retired" if k in self.books and self.books[k].status == "retired" else "candidate"))
        self.scan.update(asof=ts, ranked=ranked, n_symbols=len(lp), n_candidates=len(scores),
                         n_qualified=sum(1 for v in scores.values() if v["qualified"]), secs=round(time.time() - t0, 2))
        self.j.kv("sa_scan", dict(asof=ts, rules=self.scan_rules, liquidity=self.scan_liq, ranked=ranked,
                                  log=self.scan["log"][-60:], active=self.scan["active"], n_symbols=len(lp),
                                  n_candidates=len(scores), n_qualified=self.scan["n_qualified"], secs=self.scan["secs"],
                                  universe=len(self.coins) - 2, n_liquid=self.scan.get("n_liquid"),
                                  dexes=self.universe_by_dex(), liquidity_min=self.scan_liq["min_vlm"]))
        log.info("scan: %d symbols, %d candidates, %d qualified, +%d -%d, %d scanner pairs active (%.1fs)",
                 len(lp), len(scores), self.scan["n_qualified"], len(added), len(retired), len(self.scan["active"]), time.time() - t0)

    def universe_by_dex(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for s, c in self.coins.items():
            if s not in ("QQQ", "TLT"):
                out[c.split(":")[0]] = out.get(c.split(":")[0], 0) + 1
        return out

    def live_scan(self):
        """Every engine step: live z of every qualified scan candidate off the shared quotes (vectorized), and
        alerts when |z| crosses ALERT_LEVELS upward. Display/alert only; entries still need a bar-close signal."""
        cands = [r for r in self.scan.get("ranked", []) if r.get("qualified") and "alpha" in r]
        px = {s: self.mids.get(s) for c in cands for s in (c["a"], c["b"])}
        zs = SC.live_z(cands, px)
        ts = _now()
        out = []
        for c, z in zip(cands, zs):
            out.append(dict(key=c["key"], a=c["a"], b=c["b"], z=z, z_bar=c.get("z"), beta=c.get("beta"),
                            p=c.get("p"), hl=c.get("hl"), status=c.get("status")))
            if z is None:
                continue
            lvl = max((L for L in ALERT_LEVELS if abs(z) >= L), default=0.0)
            prev = self._alert_lvl.get(c["key"], 0.0)
            if lvl > prev:
                self.alerts.append(dict(ts=ts, key=c["key"], level=lvl, z=round(z, 3), beta=c.get("beta"),
                                        status=c.get("status"), side="short spread" if z > 0 else "long spread",
                                        on_start=not getattr(self, "_alerts_primed", False)))
                self._alert_lvl[c["key"]] = lvl
            elif prev and abs(z) < prev - 0.25:            # hysteresis: re-arm once it comes back
                self._alert_lvl[c["key"]] = max((L for L in ALERT_LEVELS if abs(z) >= L + 0.25), default=0.0)
        self.alerts = self.alerts[-60:]
        self._alerts_primed = True
        self.cand_live = sorted(out, key=lambda r: -abs(r["z"] or 0))

    # ---------------------------------------------------------------- ML meta-label
    def ml_check(self, b: PairBook, side: int) -> tuple[bool, float, dict]:
        """Returns (allowed, p, features). Shadow mode always allows; live mode vetoes p < threshold."""
        m = self._model_mtime()
        if m != self.model_mtime:
            self.model, self.model_mtime = ML.MetaModel.load(), m
        if self.model is None:
            return True, math.nan, {}
        try:
            A, B = self.bars.arr(b.a), self.bars.arr(b.b)
            x, y = np.log(A), np.log(B)
            beta = S.BETA_FN[b.p["beta"]](x, y, self._W(b.p))
            z = S.zscore(x, y, beta, int(b.p["L"]))
            ny = datetime.fromisoformat(self.bars.labels[-1]).astimezone(NY)
            c = self.rules["costs"]
            f = ML.features_at(len(A) - 1, A, B, self.bars.arr("QQQ"), self.bars.arr("TLT"), beta, z, side,
                               ny.hour, ny.weekday(), b.b == "QQQ", c["fund_long"], c["fund_short"])
            p = self.model.prob(f)
        except Exception as e:  # noqa: BLE001
            log.warning("ML features %s: %r", b.key, e)
            return True, math.nan, {}
        ok = self.model.allow(p)
        live = self.model.mode == "live"
        b.ml_p = p
        b.ml_note = ("take" if ok else "veto") + ("" if live else " (shadow)")
        self.ml_log.append(dict(ts=_now(), pair=b.key, side=side, p=p, decision=b.ml_note, mode=self.model.mode,
                                version=self.model.meta.get("version")))
        del self.ml_log[:-60]
        return (ok or not live), p, f

    # ---------------------------------------------------------------- accounting
    def px(self, sym):
        return self.mids.get(sym, math.nan)

    def open_count(self):
        return sum(1 for b in self.books.values() if b.side)

    def gross(self):
        return sum(b.gross(self.px(b.a), self.px(b.b)) for b in self.books.values() if b.side)

    def equity(self):
        return sum(b.realized + b.upnl(self.px(b.a), self.px(b.b)) for b in self.books.values())

    def ny_day(self):
        return datetime.now(timezone.utc).astimezone(NY).date().isoformat()

    def day_pnl(self):
        return self.equity() - self.day_start_equity

    def quote_age(self):
        return time.time() - self.mid_ts if self.mid_ts else float("inf")

    def price_age(self):
        """Age of the price itself at the source (websocket push / REST receive time), when the feed reports it;
        otherwise the time since the engine last read a quote."""
        f = getattr(self, "feed_obj", None)
        try:
            return float(f.price_age()) if f is not None and hasattr(f, "price_age") else self.quote_age()
        except Exception:  # noqa: BLE001
            return self.quote_age()

    def stale(self):
        return self.quote_age() > self.risk.cfg["stale_s"]

    # ---------------------------------------------------------------- quotes
    def poll(self) -> bool:
        try:
            m = self.fetch_mids()
        except Exception as e:  # noqa: BLE001
            self.poll_errors += 1
            log.warning("quote poll failed: %r", e)
            return False
        now = time.time()
        q = {}
        for sym, coin in self.coins.items():
            if coin in m:
                v = m[coin] * self.fac.get(sym, 1.0)
                if self.mids.get(sym) != v:
                    self.mid_changed[sym] = now
                q[sym] = v
        dt = (now - self.mid_ts) / (365.25 * 86400) if self.mid_ts else 0.0
        dt = min(dt, 3 / 365)
        self.mids.update(q)
        self.mid_ts = now
        self.polls += 1
        fl, fs = self.rules["costs"]["fund_long"], self.rules["costs"]["fund_short"]
        for b in self.books.values():           # funding accrual on calendar time
            if b.side and dt > 0:
                f = 0.0
                for qty, sym in ((b.qa, b.a), (b.qb, b.b)):
                    f -= (fl if qty > 0 else -fs) * abs(qty) * self.px(sym) * dt
                b.funding += f
                b.funding_total += f
        return True

    # ---------------------------------------------------------------- signals
    def compute(self, b: PairBook, live: bool = False):
        """beta, z, spread (and allow) at the last completed bar; live=True appends the current quotes as a
        provisional bar (display only, never traded)."""
        A, B = self.bars.arr(b.a), self.bars.arr(b.b)
        if live:
            A, B = np.append(A, self.px(b.a)), np.append(B, self.px(b.b))
        p = b.p
        x, y = np.log(A), np.log(B)
        beta = S.BETA_FN[p["beta"]](x, y, self._W(p))
        z = S.zscore(x, y, beta, int(p["L"]))
        return float(beta[-1]), float(z[-1]), float(x[-1] - beta[-1] * y[-1]), x, y, beta

    def publish_history(self, n: int = 500):
        """kv 'sa_hist': per pair chart series for the dashboard (+ coint p / Hurst on the trailing 900 bars)."""
        labels = self.bars.labels[-n:]
        ts = [int(datetime.fromisoformat(t).timestamp()) for t in labels]
        out = {"asof": _now(), "t": ts, "pairs": {}}
        for k, b in self.books.items():
            try:
                A, B = self.bars.arr(b.a), self.bars.arr(b.b)
                h = S.pair_history(A, B, b.p["beta"], int(b.p["L"]), self._W(b.p), n)
                x, y = np.log(A[-900:]), np.log(B[-900:])
                m = np.isfinite(x) & np.isfinite(y)
                eg = S.engle_granger(x[m], y[m])
                b.coint_p, b.hurst = float(eg["p"]), float(S.hurst(eg["resid"], 100))
                out["pairs"][k] = {kk: [None if not math.isfinite(v) else round(float(v), 6) for v in vv] for kk, vv in h.items()}
            except Exception as e:  # noqa: BLE001
                log.warning("history %s: %r", k, e)
        self.j.kv("sa_hist", out)

    def _hl(self, x, y, beta):
        win = int(self.rules.get("half_life_window", 450))
        if len(x) < win or not math.isfinite(beta[-1]):
            return math.nan
        return float(S.half_life(x[-win:] - beta[-1] * y[-win:]))

    def _W(self, p):
        return int(self.rules.get("beta_window", 140)) if p["beta"].startswith("ret") else S.BETA_W[p["beta"]]

    def bond_ok(self) -> tuple[bool, float]:
        q, t = np.log(self.bars.arr("QQQ")), np.log(self.bars.arr("TLT"))
        rq, rt = np.diff(q)[-140:], np.diff(t)[-140:]
        m = np.isfinite(rq) & np.isfinite(rt)
        if m.sum() < 70:
            return False, math.nan
        c = float(np.corrcoef(rq[m], rt[m])[0, 1])
        return c < 0, c

    # ---------------------------------------------------------------- orders
    def _order(self, b: PairBook, intent: str, reason: str, z: float | None) -> Order:
        self.oid += 1
        if intent == "close":
            legs = [dict(sym=b.a, coin=b.coin_a, qty=-b.qa), dict(sym=b.b, coin=b.coin_b, qty=-b.qb)]
        else:
            s = 1 if intent == "open_long" else -1
            qa, qb = S.shares_for(b.sizing, np.array([self.px(b.a)]), np.array([self.px(b.b)]),
                                  np.array([b.last_beta]), float(self.rules.get("gross_per_pair", 1000.0)))
            legs = [dict(sym=b.a, coin=b.coin_a, qty=s * float(qa[0])), dict(sym=b.b, coin=b.coin_b, qty=-s * float(qb[0]))]
        return Order(self.oid, _now(), b.key, intent, reason, legs, z)

    def execute(self, b: PairBook, intent: str, reason: str, z: float | None = None) -> bool:
        o = self._order(b, intent, reason, z)
        self.j.event("order", **asdict(o))
        why = self.risk.pre_trade(self, o, self.mids)
        if why:
            o.state, o.note = "RISK_REJECTED", why
            self.j.event("order", **asdict(o))
            b.block = why
            self._recent(dict(ts=o.ts, kind="reject", pair=b.key, intent=intent, note=why))
            log.info("risk rejected %s %s: %s", b.key, intent, why)
            return False
        o.state = "SUBMITTED"
        self.j.event("order", **asdict(o))
        try:
            fills = self.broker.submit(o, self.mids)
        except BrokerReject as e:
            o.state, o.note = "REJECTED", str(e)
            self.j.event("order", **asdict(o))
            b.block = str(e)
            return False
        for f in fills:
            self.j.event("fill", **asdict(f))
        o.state = "FILLED"
        self.j.event("order", **asdict(o))
        self._apply(b, o, fills, reason)
        b.block = ""
        self.save()
        return True

    def _apply(self, b: PairBook, o: Order, fills: list[Fill], reason: str):
        fa = next(f for f in fills if f.sym == b.a)
        fb = next(f for f in fills if f.sym == b.b)
        fee = fa.fee + fb.fee
        if o.intent == "close":
            gross_pnl = b.qa * (fa.px - b.entry_a) + b.qb * (fb.px - b.entry_b)
            entry_fee = b.open_fee
            net = gross_pnl + b.funding - fee - entry_fee
            b.realized += gross_pnl + b.funding - fee
            b.fees += fee
            b.trades += 1
            b.wins += 1 if net > 0 else 0
            ev = dict(ts=_now(), pair=b.key, side=b.side, reason=reason, entry_ts=b.entry_ts, bars=self.bar_count - b.entry_bar,
                      entry_z=b.entry_z, exit_z=o.z, qa=b.qa, qb=b.qb, entry_a=b.entry_a, entry_b=b.entry_b,
                      exit_a=fa.px, exit_b=fb.px, leg_a=b.qa * (fa.px - b.entry_a), leg_b=b.qb * (fb.px - b.entry_b),
                      funding=b.funding, fees=fee + entry_fee, pnl=net)
            self.j.event("close", **ev)
            self._recent(dict(kind="close", **ev))
            log.info("CLOSE %s %s pnl $%.2f (%s)", b.key, "long" if b.side > 0 else "short", net, reason)
            b.side, b.qa, b.qb, b.funding, b.open_fee = 0, 0.0, 0.0, 0.0, 0.0
            if reason in ("z stop", "$ stop", "kill"):
                b.cool = True
        else:
            b.side = 1 if o.intent == "open_long" else -1
            b.qa, b.qb = fa.qty, fb.qty
            b.entry_a, b.entry_b = fa.px, fb.px
            b.entry_ts, b.entry_bar, b.entry_z = _now(), self.bar_count, o.z or 0.0
            b.realized -= fee
            b.fees += fee
            b.open_fee = fee
            b.funding = 0.0
            ml = self._ml_ctx.pop(b.key, {})
            ev = dict(ts=_now(), pair=b.key, side=b.side, qa=b.qa, qb=b.qb, px_a=fa.px, px_b=fb.px, z=o.z,
                      beta=b.last_beta, tmax=b.tmax, hl=b.hl, coint_p=b.coint_p, hurst=b.hurst, fee=fee,
                      status=b.status, sizing=b.sizing, ml_p=ml.get("p"), ml_mode=ml.get("mode"),
                      ml_version=ml.get("version"), features=ml.get("features"))
            self.j.event("open", **ev)
            self._recent(dict(kind="open", **ev))
            log.info("OPEN %s %s z=%.2f qa=%.3f qb=%.3f", b.key, "long" if b.side > 0 else "short", o.z or 0, b.qa, b.qb)

    def _recent(self, d):
        self.recent.append(_clean(d))
        del self.recent[:-60]

    # ---------------------------------------------------------------- bar close
    def on_bar(self, close: datetime):
        """A session bar closed: record it, recompute signals, decide exits then entries."""
        lab = label_of(close).astimezone(timezone.utc).isoformat()
        px = {s: self.mids[s] for s in self.coins if s in self.mids}
        if not self.bars.add(lab, px):
            return
        self.bar_count += 1
        self.bar_px = dict(px)
        self.last_close_iso = close.astimezone(timezone.utc).isoformat()
        ok_bond, self.bond_corr = self.bond_ok()
        try:
            self.run_scan()
        except Exception as e:  # noqa: BLE001
            log.exception("scan failed: %r", e)
        sig = {}
        for b in self.books.values():
            try:
                beta, z, spread, x, y, barr = self.compute(b)
                h = self._hl(x, y, barr)
                b.hl_now = h
                if not b.side:
                    b.hl = h
            except Exception as e:  # noqa: BLE001  (one bad pair never stops the bar)
                log.warning("signal %s failed: %r", b.key, e)
                continue
            b.last_beta, b.last_z, b.last_spread = beta, z, spread
            b.allow = (ok_bond if b.p.get("filt") == "bond" else True) and math.isfinite(z)
            sig[b.key] = [z, beta, spread]
            if not math.isfinite(z):
                continue
            p = b.p
            if b.cool and abs(z) < p["z_in"]:
                b.cool = False
            if b.side:
                r = None
                if (b.side == 1 and z >= -p["z_out"]) or (b.side == -1 and z <= p["z_out"]):
                    r = "target (z back)"
                elif p["z_stop"] > 0 and abs(z) >= p["z_stop"]:
                    r = "z stop"
                elif b.tmax > 0 and self.bar_count - b.entry_bar >= b.tmax:
                    r = "time stop"
                if r:
                    self.execute(b, "close", r, z)
        # entries: largest |z| first
        cands = sorted((b for b in self.books.values() if not b.side and math.isfinite(b.last_z)),
                       key=lambda b: -abs(b.last_z))
        for b in cands:
            p, z = b.p, b.last_z
            want = 0
            if p.get("entry", "level") == "level":
                want = 1 if z <= -p["z_in"] else (-1 if z >= p["z_in"] else 0)
            else:
                if z <= -p["z_in"]:
                    b.armed = 1
                elif z >= p["z_in"]:
                    b.armed = -1
                elif b.armed == 1 and -p["z_in"] < z < -p["z_out"]:
                    want = 1
                elif b.armed == -1 and p["z_out"] < z < p["z_in"]:
                    want = -1
                elif abs(z) <= p["z_out"]:
                    b.armed = 0
            if not want:
                b.block = ""
                continue
            if not b.enabled:
                b.block = "pair disabled"
                continue
            if b.status == "retired":
                b.block = "retired by the scanner (no new entries)"
                continue
            if b.status == "extra":
                b.block = "G-only pair (Live never trades the extra pairs)"
                continue
            sk = [t for t in (b.a, b.b) if t in self.skip]
            if sk:
                b.block = f"manual skip: {', '.join(sk)} (set on the dashboard)"
                continue
            if self.live_entries == "core" and b.key not in self.core:
                b.block = "Live entries are core-17 only (open scanner positions run to their exits; shadows unchanged)"
                continue
            if b.cool:
                b.block = "cool-down after stop"
                continue
            if not b.allow:
                b.block = f"bond filter (QQQ-TLT corr {self.bond_corr:+.2f} >= 0)"
                continue
            b.tmax = int(S.tmax_from_hl(np.array([b.hl]), p["tk"], p["L"])[0])
            ok, mp_, feats = self.ml_check(b, want)
            self._ml_ctx[b.key] = dict(p=mp_, features=feats, mode=self.model.mode if self.model else None,
                                       version=self.model.meta.get("version") if self.model else None)
            if not ok:
                b.block = f"ML veto p={mp_:.2f} < {self.model.meta.get('threshold', 0.5):.2f}"
                self.j.event("ml", ts=_now(), pair=b.key, side=want, p=mp_, decision="veto", features=feats)
                continue
            self.execute(b, "open_long" if want > 0 else "open_short", "z entry", z)
            b.armed = 0
        self.reconcile()
        self.publish_history()
        with self.j.lock:
            self.j.db.execute("INSERT OR REPLACE INTO bars VALUES(?,?)", (lab, json.dumps(_clean({"px": px, "sig": sig, "bond_corr": self.bond_corr}))))
            ts = _now()
            self.j.db.executemany("INSERT INTO equity VALUES(?,?,?)", [(ts, "total", self.equity())] +
                                  [(ts, k, b.realized + b.upnl(self.px(b.a), self.px(b.b))) for k, b in self.books.items()])
            self.j.db.commit()
        self.save()
        for sb in self.shadows:                # shadow books decide AFTER the live book, on the same signals
            try:
                sb.on_bar()
            except Exception as e:  # noqa: BLE001  (a shadow failure never affects the live book)
                log.exception("shadow %s on_bar failed: %r", getattr(sb, "id", "?"), e)
        log.info("bar %s closed: %d open, equity $%.2f, bond corr %+.2f", lab, self.open_count(), self.equity(), self.bond_corr)

    # ---------------------------------------------------------------- reconciliation
    def reconcile(self) -> dict:
        pos: dict[tuple, float] = {}
        for f in self.j.fills():
            pos[(f["pair"], f["sym"])] = pos.get((f["pair"], f["sym"]), 0.0) + f["qty"]
        bad = []
        for k, b in self.books.items():
            for sym, q in ((b.a, b.qa), (b.b, b.qb)):
                fq = pos.get((k, sym), 0.0)
                if abs(fq - (q if b.side else 0.0)) > 1e-6:
                    bad.append(dict(pair=k, sym=sym, book=q if b.side else 0.0, fills=fq))
        for (k, sym), fq in pos.items():
            if k not in self.books and abs(fq) > 1e-6:
                bad.append(dict(pair=k, sym=sym, book=0.0, fills=fq))
        self.last_recon = dict(ts=_now(), ok=not bad, mismatches=bad, positions=self.open_count())
        if bad:
            self.j.event("recon", **self.last_recon)
            if not self.risk.kill:
                self.risk.kill, self.risk.kill_reason = True, "reconciliation mismatch"
                log.error("reconciliation mismatch %s: kill switch ON", bad)
        return self.last_recon

    # ---------------------------------------------------------------- tick (every poll)
    def tick(self):
        d = self.ny_day()
        if d != self.day:
            self.day, self.day_start_equity = d, self.equity()
        # manual kill / un-kill commands from the dashboard
        cmd = self.j.kv("sa_cmd")
        if cmd and cmd.get("seq") != getattr(self, "_cmd_seq", None):
            self._cmd_seq = cmd.get("seq")
            if cmd.get("kill") is True:
                self.risk.kill, self.risk.kill_reason = True, "manual (dashboard)"
                self.j.event("risk", ts=_now(), action="kill on", reason="manual")
            elif cmd.get("kill") is False:
                self.risk.kill, self.risk.kill_reason = False, ""
                self.j.event("risk", ts=_now(), action="kill off", reason="manual")
            if cmd.get("flatten"):
                self.flatten("manual flatten")
            if cmd.get("skip"):
                t = str(cmd["skip"]).upper().strip()
                if cmd.get("on", True):
                    self.skip.add(t)
                else:
                    self.skip.discard(t)
                self.j.event("risk", ts=_now(), action="skip on" if cmd.get("on", True) else "skip off", ticker=t,
                             by=cmd.get("by"))
                log.warning("manual skip %s: %s", "ON" if cmd.get("on", True) else "OFF", t)
            self.save()
        if self.stale():
            return
        for b in self.books.values():
            if b.side:
                u = b.upnl(self.px(b.a), self.px(b.b)) - b.open_fee
                if self.risk.cfg["usd_stop"] > 0 and u <= -self.risk.cfg["usd_stop"]:
                    self.execute(b, "close", "$ stop", b.last_z)
        if self.day_pnl() <= -self.risk.cfg["daily_loss_kill"] and self.risk.halt_day != d:
            self.risk.halt_day = d
            self.j.event("risk", ts=_now(), action="daily loss kill", day_pnl=self.day_pnl())
            log.error("daily loss %.2f <= -%.0f: flattening, entries halted today", self.day_pnl(), self.risk.cfg["daily_loss_kill"])
            self.flatten("daily loss kill")
        # kill switch: no new entries; open pairs are flattened, except after a reconciliation mismatch
        # (the book cannot be trusted then: positions are left for a human to check)
        if self.risk.kill and self.open_count() and self.risk.kill_reason != "reconciliation mismatch":
            self.flatten("kill")

    def flatten(self, why):
        for b in self.books.values():
            if b.side:
                self.execute(b, "close", "kill" if why != "daily loss kill" else why, b.last_z)

    # ---------------------------------------------------------------- snapshot for the dashboard
    def earnings_info(self) -> dict:
        """Upcoming earnings (last session .. next 10 sessions) for every ticker in the books. Display only."""
        try:
            from . import earnings_cal as EC
            cal, on = EC.get(), EC.ny_today()
            names = sorted({t for b in self.books.values() for t in (b.a, b.b)})
            if time.time() - getattr(self, "_earn_t", 0) > 60:
                self._earn = {t: e for t in names if (e := cal.upcoming(t, on, ahead=10))}
                self._earn_meta = dict(status=cal.status, source=cal.source, asof=cal.asof, ahead=10,
                                       n_names=len(cal.events), checked=len(names), note=cal.status_payload().get("note"))
                self._earn_t = time.time()
        except Exception:  # noqa: BLE001
            self._earn, self._earn_meta = getattr(self, "_earn", {}), dict(status="unavailable")
        return getattr(self, "_earn", {})

    def snapshot(self) -> dict:
        now = datetime.now(timezone.utc)
        earn = self.earnings_info()
        pairs = []
        for k, b in self.books.items():
            zl = bl = math.nan
            try:
                if math.isfinite(self.px(b.a)) and math.isfinite(self.px(b.b)):
                    A, B = self.bars.arr(b.a)[-b.p["L"] - 2:], self.bars.arr(b.b)[-b.p["L"] - 2:]
                    x = np.log(np.append(A, self.px(b.a))); y = np.log(np.append(B, self.px(b.b)))
                    bl = b.last_beta
                    zl = float(S.zscore(x, y, np.full(len(x), bl), int(b.p["L"]))[-1])
            except Exception:  # noqa: BLE001
                pass
            tail = self.live_z.setdefault(k, [])
            if not tail or time.time() - tail[-1][0] >= 15:
                tail.append([time.time(), zl, self.px(b.a), self.px(b.b)])
                del tail[:-240]
            state = ("LONG spread" if b.side > 0 else "SHORT spread") if b.side else (
                "armed" if b.armed else ("cool-down" if b.cool else "flat"))
            pairs.append(dict(key=k, a=b.a, b=b.b, coin_a=b.coin_a, coin_b=b.coin_b, enabled=b.enabled,
                              px_a=self.px(b.a), px_b=self.px(b.b), beta=b.last_beta, z=b.last_z, z_live=zl,
                              spread=b.last_spread, params={kk: b.p.get(kk) for kk in ("beta", "L", "z_in", "z_out", "z_stop", "filt", "tk", "entry")},
                              state=state, side=b.side, qa=b.qa, qb=b.qb, entry_a=b.entry_a, entry_b=b.entry_b,
                              entry_z=b.entry_z, entry_ts=b.entry_ts, bars_held=self.bar_count - b.entry_bar if b.side else 0,
                              tmax=b.tmax, hl=b.hl, coint_p=b.coint_p, hurst=b.hurst, status=b.status, sizing=b.sizing,
                              ml_p=b.ml_p, ml_note=b.ml_note, liq=self.pair_liq(b), upnl=b.upnl(self.px(b.a), self.px(b.b)), funding=b.funding,
                              realized=b.realized, fees=b.fees, trades=b.trades, wins=b.wins, allow=b.allow, block=b.block,
                              quote_age_a=time.time() - self.mid_changed.get(b.a, 0) if self.mid_changed.get(b.a) else None,
                              quote_age_b=time.time() - self.mid_changed.get(b.b, 0) if self.mid_changed.get(b.b) else None,
                              earn=[e for e in (earn.get(b.a), earn.get(b.b)) if e],
                              skipped=[t for t in (b.a, b.b) if t in self.skip],
                              live=[[round(t), z_, pa, pb] for t, z_, pa, pb in tail]))
        nc = next_close(now)
        return dict(strategy="statarb_v2_paper", paper_only=True, broker=self.broker.name, asof=_now(),
                    session=dict(open=in_session(now), next_close=nc.astimezone(timezone.utc).isoformat(),
                                 last_close=self.last_close_iso, bars=len(self.bars.labels), bar_count=self.bar_count),
                    feed=dict(source=getattr(getattr(self, "feed_obj", None), "source", None) or getattr(self, "feed_source", "Hyperliquid REST allMids"),
                              polls=self.polls, errors=self.poll_errors, quote_age_s=self.quote_age(), poll_s=POLL_S,
                              price_age_s=self.price_age(), loop_ms=getattr(self, "loop_ms", None),
                              uptime_s=time.time() - self.t0),
                    qqq=self.px("QQQ"), tlt=self.px("TLT"), bond_corr=self.bond_corr,
                    totals=dict(equity=self.equity(), realized=sum(b.realized for b in self.books.values()),
                                unrealized=sum(b.upnl(self.px(b.a), self.px(b.b)) for b in self.books.values()),
                                fees=sum(b.fees for b in self.books.values()),
                                funding=sum(b.funding_total for b in self.books.values()),
                                trades=sum(b.trades for b in self.books.values()),
                                wins=sum(b.wins for b in self.books.values()), day_pnl=self.day_pnl()),
                    risk=self.risk.status(self), recon=self.last_recon, pairs=pairs,
                    earnings=dict(**getattr(self, "_earn_meta", {}), upcoming=sorted(earn.values(), key=lambda e: e["impact_session"]),
                                  skip=sorted(self.skip)), recent=self.recent[-40:],
                    scanner=dict(enabled=self.scan_on, asof=self.scan.get("asof"), active=len(self.scan["active"]),
                                 n_qualified=self.scan.get("n_qualified"), n_candidates=self.scan.get("n_candidates"),
                                 n_symbols=self.scan.get("n_symbols"), universe=len(self.coins) - 2,
                                 n_liquid=self.scan.get("n_liquid"), secs=self.scan.get("secs"),
                                 dexes=self.universe_by_dex(), live_asof=_now(), live=self.cand_live[:60],
                                 alerts=self.alerts[-40:], alert_levels=list(ALERT_LEVELS),
                                 max_active=self.scan_rules.get("max_active"),
                                 max_per_ticker=self.scan_rules.get("max_per_ticker"),
                                 live_entries=self.live_entries),
                    ml=dict(loaded=self.model is not None, mode=self.model.mode if self.model else None,
                            version=self.model.meta.get("version") if self.model else None,
                            model=self.model.meta.get("model") if self.model else None,
                            threshold=self.model.meta.get("threshold") if self.model else None,
                            trained=self.model.meta.get("trained") if self.model else None, recent=self.ml_log[-30:]),
                    rules=dict(version=self.rules.get("version"), sizing=self.rules.get("sizing"),
                               gross_per_pair=self.rules.get("gross_per_pair"), bar=self.rules.get("bar"),
                               costs=self.rules.get("costs")))

    # ---------------------------------------------------------------- main loop
    def start(self):
        self.restore()
        if os.environ.get("SG_DEPTH", "1") != "0":
            threading.Thread(target=self._depth_loop, name="statarb-depth", daemon=True).start()
        c = self.j.kv("sa_cmd")                   # a dashboard command issued before this restart is not replayed
        self._cmd_seq = c.get("seq") if c else None
        n = self.bars.backfill(self.coins, self.fac, fetch=self.fetch_candles)
        try:
            g = self.bars.fill_gaps(self.coins, self.fac, fetch=self.fetch_candles)
            if g:
                log.info("bars: %d missing prices filled from 30m candles (symbols new to the universe)", g)
        except Exception as e:  # noqa: BLE001
            log.warning("gap fill failed: %r", e)
        log.info("bars: %d in store (%d back-filled from 30m candles), last %s", len(self.bars.labels), n,
                 self.bars.labels[-1] if self.bars.labels else None)
        lc = last_close(datetime.now(timezone.utc))
        if lc and not self.last_close_iso:
            self.last_close_iso = lc.astimezone(timezone.utc).isoformat()
        self.poll()
        ok, self.bond_corr = self.bond_ok()
        for b in self.books.values():         # signals at the last completed bar (no trading on restart)
            try:
                b.last_beta, b.last_z, b.last_spread, x, y, barr = self.compute(b)
                if not b.side:
                    b.hl = self._hl(x, y, barr)
                b.allow = (ok if b.p.get("filt") == "bond" else True) and math.isfinite(b.last_z)
            except Exception as e:  # noqa: BLE001
                log.warning("signal %s: %r", b.key, e)
        try:
            self.run_scan()
            for b in self.books.values():
                if b.key not in self.core and not math.isfinite(b.last_z):
                    b.last_beta, b.last_z, b.last_spread, x, y, barr = self.compute(b)
                    b.hl = self._hl(x, y, barr)
        except Exception as e:  # noqa: BLE001
            log.exception("scan failed: %r", e)
        for b in self.books.values():
            if not math.isfinite(b.hl_now):
                b.hl_now = b.hl
        self.reconcile()
        self.publish_history()
        self.save()
        for sb in self.shadows:
            try:
                sb.restore()
                if hasattr(sb, "warmup_bars"):
                    sb.warmup_bars()
                sb.reconcile()
                sb.save()
            except Exception as e:  # noqa: BLE001
                log.exception("shadow %s restore failed: %r", getattr(sb, "id", "?"), e)

    def step(self, now: datetime | None = None):
        now = now or datetime.now(timezone.utc)
        self.poll()
        if time.time() - getattr(self, "_scan_ts", 0.0) >= HEAVY_S:
            self._scan_ts = time.time()
            try:
                self.live_scan()
            except Exception as e:  # noqa: BLE001
                log.warning("live scan failed: %r", e)
        c30 = last_close30(now)
        if c30 and not self.stale():
            for sb in self.shadows:
                fn = getattr(sb, "maybe_on_close30", None)
                if fn:
                    try:
                        fn(c30, now)
                    except Exception as e:  # noqa: BLE001
                        log.exception("shadow %s 30m bar failed: %r", getattr(sb, "id", "?"), e)
        lc = last_close(now)
        if lc and lc.astimezone(timezone.utc).isoformat() > (self.last_close_iso or "") and not self.stale():
            if (now - lc).total_seconds() <= self.risk.cfg.get("max_bar_gap_s", 300):
                self.on_bar(lc)
            else:                                  # we were down over that close: catch up bars, do not trade stale signals
                self.bar_count += self.bars.backfill(self.coins, self.fac, now=now, fetch=self.fetch_candles)
                self.last_close_iso = lc.astimezone(timezone.utc).isoformat()
                self.j.event("risk", ts=_now(), action="missed bar close", close=self.last_close_iso,
                             note="bars back-filled from candles; no orders on a late signal")
                self.save()
        self.tick()
        heavy = time.time() - getattr(self, "_heavy_ts", 0.0) >= HEAVY_S
        if heavy:
            self._heavy_ts = time.time()
            self.j.kv("sa_live", self.snapshot())
        for sb in self.shadows:
            try:
                sb.tick()
                if heavy:
                    sb.publish()
            except Exception as e:  # noqa: BLE001
                log.exception("shadow %s tick failed: %r", getattr(sb, "id", "?"), e)

    def run_forever(self, stop: threading.Event | None = None):
        stop = stop or threading.Event()
        self.start()
        log.info("statarb PAPER engine: %d pairs, broker=%s, rules v%s", len(self.books), self.broker.name, self.rules.get("version"))
        n, tot, worst, t_rep = 0, 0.0, 0.0, time.time()
        while not stop.is_set():
            t = time.time()
            try:
                self.step()
            except Exception as e:  # noqa: BLE001
                log.exception("step failed: %r", e)
            dt = time.time() - t
            n, tot, worst = n + 1, tot + dt, max(worst, dt)
            self.loop_ms = dict(avg=round(1000 * tot / n, 1), max=round(1000 * worst, 1), target=int(POLL_S * 1000))
            if time.time() - t_rep >= 600:            # every 10 min: proof the loop keeps up on the free instance
                log.info("engine loop: %d passes, avg %.0f ms, max %.0f ms (target every %.0f ms)", n, 1000 * tot / n, 1000 * worst, 1000 * POLL_S)
                n, tot, worst, t_rep = 0, 0.0, 0.0, time.time()
            stop.wait(max(0.02, POLL_S - dt))


class SAPgMirror:
    """Postgres mirror of the stat-arb journal for disk-less hosts (Render free). Uses the grid mirror's
    sg_grid_* tables under its own namespace 'statarb_paper' and never touches the grid config."""

    def __init__(self, url: str, ns: str = "statarb_paper", every_s: float = 30.0, bars_keep: int = KEEP_BARS):
        import psycopg
        from .persist import GRID_DDL
        self.url, self.ns, self.every_s, self.bars_keep = url, ns, every_s, bars_keep
        self.conn = psycopg.connect(url, autocommit=True, connect_timeout=10)
        with self.conn.cursor() as c:
            c.execute(GRID_DDL)
        self._stop = threading.Event()
        self.last_id, self.last_eq, self.last_bar = 0, "", ""

    @staticmethod
    def from_env():
        import os
        url = os.environ.get("DATABASE_URL") or os.environ.get("SPREADGRID_DATABASE_URL")
        if not url:
            return None
        try:
            return SAPgMirror(url)
        except Exception as e:  # noqa: BLE001
            log.error("statarb Postgres mirror disabled (%s)", type(e).__name__)
            return None

    def restore(self, path: str) -> dict:
        Journal(path)                                     # create tables
        with self.conn.cursor() as c:
            c.execute("SELECT k, v FROM sg_grid_kv WHERE ns=%s", (self.ns,)); kv = c.fetchall()
            c.execute("SELECT id, ts, data FROM sg_grid_trades WHERE ns=%s ORDER BY id", (self.ns,)); tr = c.fetchall()
            c.execute("SELECT ts, book, equity FROM sg_grid_equity WHERE ns=%s ORDER BY ts", (self.ns,)); eq = c.fetchall()
            c.execute("SELECT ts, data FROM sg_grid_bars WHERE ns=%s ORDER BY ts DESC LIMIT %s", (self.ns, self.bars_keep))
            bars = c.fetchall()
        db = sqlite3.connect(path, timeout=30)
        db.executemany("INSERT OR REPLACE INTO kv VALUES(?,?)", kv)
        db.executemany("INSERT OR IGNORE INTO trades(id,ts,data) VALUES(?,?,?)", tr)
        if eq and not db.execute("SELECT 1 FROM equity LIMIT 1").fetchone():
            db.executemany("INSERT INTO equity VALUES(?,?,?)", eq)
        db.executemany("INSERT OR REPLACE INTO bars VALUES(?,?)", bars)
        db.commit(); db.close()
        self.last_id = max([t[0] for t in tr], default=0)
        self.last_eq = max([r[0] for r in eq], default="")
        self.last_bar = max([r[0] for r in bars], default="")
        log.info("statarb restored from Postgres: %d keys, %d events, %d bars", len(kv), len(tr), len(bars))
        return {"keys": len(kv), "events": len(tr), "bars": len(bars)}

    def push(self, db) -> None:
        kv = db.execute("SELECT k, v FROM kv WHERE k NOT IN ('sa_hist', 'sa_live', 'sh_live')").fetchall()   # rebuilt on start
        tr = db.execute("SELECT id, ts, data FROM trades WHERE id > ? ORDER BY id", (self.last_id,)).fetchall()
        eq = db.execute("SELECT ts, book, equity FROM equity WHERE ts > ? ORDER BY ts", (self.last_eq,)).fetchall()
        bars = db.execute("SELECT ts, data FROM bars WHERE ts > ? ORDER BY ts", (self.last_bar,)).fetchall()
        with self.conn.cursor() as c:
            with self.conn.transaction():
                c.executemany("INSERT INTO sg_grid_kv(ns,k,v,updated) VALUES(%s,%s,%s,now()) ON CONFLICT(ns,k) "
                              "DO UPDATE SET v=EXCLUDED.v, updated=now()", [(self.ns, k, v) for k, v in kv])
                if tr:
                    c.executemany("INSERT INTO sg_grid_trades VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING", [(self.ns, *r) for r in tr])
                if eq:
                    c.executemany("INSERT INTO sg_grid_equity VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING", [(self.ns, *r) for r in eq])
                if bars:
                    c.executemany("INSERT INTO sg_grid_bars VALUES(%s,%s,%s) ON CONFLICT(ns,ts) DO UPDATE SET data=EXCLUDED.data",
                                  [(self.ns, *r) for r in bars])
        self.last_id = tr[-1][0] if tr else self.last_id
        self.last_eq = eq[-1][0] if eq else self.last_eq
        self.last_bar = bars[-1][0] if bars else self.last_bar

    def start(self, path: str) -> None:
        def loop():
            db = sqlite3.connect(path, timeout=30)
            while not self._stop.wait(self.every_s):
                try:
                    self.push(db)
                except Exception as e:  # noqa: BLE001
                    log.warning("statarb Postgres push failed (%s); retrying", type(e).__name__)
                    try:
                        import psycopg
                        self.conn = psycopg.connect(self.url, autocommit=True, connect_timeout=10)
                    except Exception:  # noqa: BLE001
                        pass
        threading.Thread(target=loop, name="statarb-pg-mirror", daemon=True).start()


def main(db="state/statarb_paper.db", mirror=None, stop: threading.Event | None = None, fetch_mids_fn=None):
    db = str(ROOT / db) if not Path(db).is_absolute() else db
    if mirror is None:
        mirror = SAPgMirror.from_env()
    if mirror:
        try:
            mirror.restore(db)
        except Exception as e:  # noqa: BLE001
            log.error("statarb Postgres restore failed (%r); starting from the local journal", e)
    eng = StatArbEngine(db, fetch_mids_fn=fetch_mids_fn or fetch_mids)
    eng.feed_obj = getattr(fetch_mids_fn, "__self__", None)
    eng.feed_source = getattr(eng.feed_obj, "source", "Hyperliquid REST allMids (own poller)")
    if os.environ.get("SG_STATARB_SHADOW", "1") != "0":
        try:
            from .statarb_shadow import attach
            for sb in attach(eng, db, mirror or None):
                if getattr(sb, "mirror", None):
                    sb.mirror.start(sb.db_path)
        except Exception as e:  # noqa: BLE001
            log.exception("shadow books not started: %r", e)
    if mirror:
        mirror.start(db)
    eng.run_forever(stop)
