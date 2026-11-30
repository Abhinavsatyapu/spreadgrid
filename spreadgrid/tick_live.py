"""Low-latency paper engine: beta_capture on 100-trade and 1000-trade bars, 1 share : 1 share.

Hot path, per websocket message (asyncio, one event loop, no threads, no I/O):
    recv -> parse (orjson) -> last-price array update (O(1) per trade)
         -> on the clock coin (xyz:XYZ100): trade counter; every N trades a bar closes:
            O(m) incremental betas / residual z, O(1) EMA regime, exits/entries
         -> intents -> asyncio.Queue (put_nowait)            [signal timestamp]
    order task: fill a pre-built order template (asset id, size decimals, IOC limit) with side, size and
         an aggressive limit price -> PaperBroker fill            [order-sent timestamp]
Off the hot path: a writer thread batches SQLite journal writes (trades, equity, kv) every second;
the dashboard reads the journal.

Both books (100T and 1000T) run all the time from one feed; `active` is the clock whose orders go
through the order path (and is the one the desk shows first). The dashboard switches it through
kv `clock_request`.

NO REAL ORDERS: order templates are built unsigned. `sign_and_send` raises. Live trading needs a
wallet key, a signer and an exchange endpoint, which this code deliberately does not contain.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import queue
import sqlite3
import threading
import time
from collections import deque
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np

from .beta_capture import BCParams
from .beta_board import BetaBoard
from .tickbars import BarTrend, IncrementalBetas
from .vector import Costs

try:
    import orjson
    _loads = orjson.loads
except ImportError:          # pragma: no cover
    _loads = json.loads

log = logging.getLogger("spreadgrid.tick")
ROOT = Path(__file__).resolve().parents[1]
WS = "wss://api.hyperliquid.xyz/ws"
CLOCK_COIN = "xyz:XYZ100"
BOND_COIN = "xyz:TLT"
REASONS = {1: "regime", 2: "stop", 3: "trail", 4: "z_break", 6: "manual"}


# ------------------------------------------------------------------ one book (one clock)
class TickBook:
    """beta_capture on N-trade bars; decisions identical to beta_capture._sim (shares mode)."""

    def __init__(self, n: int, p: BCParams, names: list[str], costs: Costs, off_confirm: int = 0,
                 fund_per_bar: Optional[tuple] = None, capital: float = 500_000.0):
        self.n, self.p, self.names, self.m = n, p, names, len(names)
        self.costs, self.c = costs, (costs.fee_bps + costs.slippage_bps) * 1e-4
        self.capital = capital
        self.qt = BarTrend(p.fast, p.slow, p.thr, p.confirm)
        self.qt_off = BarTrend(p.fast, p.slow, p.thr, p.confirm * off_confirm) if off_confirm else None
        self.bt = BarTrend(p.bond_fast or p.fast, p.bond_slow or p.slow,
                           p.thr if p.bond_thr is None else p.bond_thr, p.confirm)
        self.bt_off = (BarTrend(p.bond_fast or p.fast, p.bond_slow or p.slow,
                                p.thr if p.bond_thr is None else p.bond_thr, p.confirm * off_confirm)
                       if off_confirm else None)
        self.ib = IncrementalBetas(self.m, p.beta_win, p.z_win)
        self.board = BetaBoard(names, p.beta_win)
        self.fund_per_bar = fund_per_bar          # tests: (long, short) per bar like the simulator
        m = self.m
        self.pos = np.zeros(m); self.qs = np.zeros(m); self.qh = np.zeros(m)
        self.tp = np.zeros(m); self.peak = np.zeros(m); self.g0 = np.zeros(m)
        self.et = np.zeros(m, dtype=np.int64); self.last_stop = np.full(m, -10 ** 9, dtype=np.int64)
        self.epx = np.zeros(m); self.eq_px = np.zeros(m); self.ets = [None] * m
        self.lastp = np.full(m, np.nan); self.lastq = math.nan
        self.t = -1
        self.count = 0
        self.side = 0
        self.realized = 0.0
        self.fees = 0.0
        self.funding = 0.0
        self.closed: deque = deque(maxlen=500)
        self.n_closed = self.n_wins = 0
        self.bar_ts = None
        self.out = self.ib.out
        self.sl = self.ss = np.full(m, np.nan)

    # ---- per bar -------------------------------------------------------------
    def _side(self, q: float, bond: float) -> int:
        p = self.p
        qs = self.qt.update(q)
        bs = self.bt.update(bond) if p.bond_filter else 0
        on = qs > 0 and (bs < 0 if p.bond_filter else True)
        if self.qt_off is not None:
            qo = self.qt_off.update(q)
            bo = self.bt_off.update(bond) if p.bond_filter else 0
        else:
            qo, bo = qs, bs
        off = p.reverse and qo < 0 and (bo > 0 if p.bond_filter else True)
        self.qstate, self.bstate = qs, bs
        return 1 if on else (-1 if off else 0)

    def _scores(self, P: np.ndarray, q: float):
        o, p = self.out, self.p
        beta, bu, bd, corr = o["beta"], o["beta_up"], o["beta_dn"], o["corr"]
        with np.errstate(invalid="ignore"):
            ok = (corr >= p.min_corr) & (beta >= p.beta_lo) & (beta <= p.beta_hi)
            if p.min_dollar_beta > 0:
                ok &= beta * P / q >= p.min_dollar_beta
            sl = np.where(ok & (bu >= p.min_capture * bd) & (bu > 0), bu, np.nan)
            ss = np.where(ok & (bd > 0), bd, np.nan)
        self.sl, self.ss = sl, ss
        return sl, ss

    def on_bar(self, P: np.ndarray, q: float, bond: float, ts: float, trade: bool = True,
               dt_years: float = 0.0) -> list:
        """P: stock-equivalent last prices (m,), q: QQQ, bond: TLT. Returns intents
        [(action, j, side, qs, qh, px, qpx, reason)]."""
        self.t += 1
        t = self.t
        self.bar_ts = ts
        if self.fund_per_bar is not None:
            fl, fs = self.fund_per_bar
        else:
            fl, fs = self.costs.funding_long_annual * dt_years, self.costs.funding_short_annual * dt_years
        # mark open positions
        Pm = np.where(np.isfinite(P), P, self.lastp)
        held = np.flatnonzero(self.pos)
        for j in held:
            d = self.qs[j] * (Pm[j] - self.lastp[j]) + self.qh[j] * (q - self.lastq)
            fsj = self.qs[j] * Pm[j]
            f1 = -fsj * fl if fsj > 0 else -fsj * fs
            fh = self.qh[j] * q
            f2 = -fh * fl if fh > 0 else -fh * fs
            self.funding += f1 + f2
            d += f1 + f2
            self.tp[j] += d
            if self.tp[j] > self.peak[j]:
                self.peak[j] = self.tp[j]
        self.lastp, self.lastq = Pm, q
        self.out = self.ib.update(Pm, q)
        self.board.update(self.out)
        s = self._side(q, bond)
        self.side = s
        sl, ss = self._scores(Pm, q)
        if not trade:
            return []
        intents = []
        p, z = self.p, self.out["z"]
        for j in np.flatnonzero(self.pos):
            reason = 0
            if self.pos[j] != s:
                reason = 1
            elif p.stop > 0 and self.tp[j] < -p.stop * self.g0[j]:
                reason = 2
            elif p.trail > 0 and self.peak[j] > 0 and self.peak[j] - self.tp[j] > p.trail * self.g0[j]:
                reason = 3
            elif p.z_break > 0 and z[j] == z[j] and self.pos[j] * z[j] < -p.z_break:
                reason = 4
            if reason:
                intents.append(self._exit(j, reason, ts))
        if s != 0:
            nheld = int((self.pos != 0).sum())
            if nheld < p.top_k:
                sc = sl if s > 0 else ss
                order = np.argsort(-np.where(sc == sc, sc, -1e18))
                for j in order:
                    if nheld >= p.top_k:
                        break
                    if sc[j] != sc[j] or self.pos[j] != 0 or not np.isfinite(P[j]):
                        continue
                    if t - self.last_stop[j] <= p.cool:
                        continue
                    intents.append(self._enter(j, s, Pm[j], q, ts))
                    nheld += 1
        return intents

    def _enter(self, j, s, pj, q, ts):
        a = h = float(self.p.unit_shares)
        self.pos[j] = s; self.qs[j] = s * a; self.qh[j] = -s * h
        self.g0[j] = a * pj + h * q
        cc = self.g0[j] * self.c
        self.fees += cc
        self.tp[j] = -cc
        self.peak[j] = 0.0
        self.et[j] = self.t
        self.epx[j], self.eq_px[j], self.ets[j] = pj, q, ts
        return ("open", int(j), int(s), self.qs[j], self.qh[j], float(pj), float(q), "")

    def _exit(self, j, reason, ts):
        q = self.lastq
        cc = (abs(self.qs[j]) * self.lastp[j] + abs(self.qh[j]) * q) * self.c
        self.fees += cc
        self.tp[j] -= cc
        rec = {"ticker": self.names[j], "side": "risk-on" if self.pos[j] > 0 else "risk-off",
               "stock_shares": float(self.qs[j]), "qqq_shares": float(self.qh[j]),
               "entry_px": float(self.epx[j]), "exit_px": float(self.lastp[j]),
               "entry_qqq": float(self.eq_px[j]), "exit_qqq": float(q),
               "opened": _iso(self.ets[j]), "closed": _iso(ts), "bars": int(self.t - self.et[j]),
               "pnl": float(self.tp[j]), "reason": REASONS.get(reason, str(reason)), "clock": f"{self.n}T"}
        self.realized += float(self.tp[j])
        self.closed.append(rec)
        self.n_closed += 1
        self.n_wins += self.tp[j] > 0
        if reason >= 2:
            self.last_stop[j] = self.t
        intent = ("close", int(j), int(-self.pos[j]), -self.qs[j], -self.qh[j], float(self.lastp[j]), float(q),
                  REASONS.get(reason, ""))
        self.pos[j] = 0; self.qs[j] = 0; self.qh[j] = 0
        self.last_trade = rec
        return intent

    def open_pnl(self) -> float:
        return float(self.tp[self.pos != 0].sum())

    def equity(self) -> float:
        return self.capital + self.realized + self.open_pnl()

    def view(self, P: np.ndarray, q: float) -> dict:
        pos = []
        o = self.out
        for j in np.flatnonzero(self.pos):
            b = o["beta"][j]
            pos.append({"ticker": self.names[j], "side": "risk-on" if self.pos[j] > 0 else "risk-off",
                        "stock_shares": float(self.qs[j]), "qqq_shares": float(self.qh[j]),
                        "entry_px": float(self.epx[j]), "px": float(self.lastp[j]), "entry_qqq": float(self.eq_px[j]),
                        "qqq": float(q), "pnl": float(self.tp[j]), "bars": int(self.t - self.et[j]),
                        "beta": _f(b), "net_qqq_usd": _f((b if b == b else 1.0) * self.qs[j] * self.lastp[j] + self.qh[j] * q),
                        "opened": _iso(self.ets[j])})

        def top(sc):
            k = np.argsort(-np.where(sc == sc, sc, -1e18))[:6]
            return [{"ticker": self.names[j], "score": _f(sc[j]), "beta": _f(o["beta"][j]), "beta_up": _f(o["beta_up"][j]),
                     "beta_dn": _f(o["beta_dn"][j]), "corr": _f(o["corr"][j]), "z": _f(o["z"][j])} for j in k if sc[j] == sc[j]]
        return {"clock": f"{self.n}T", "bars": self.t + 1, "in_bar": self.count % self.n, "n": self.n,
                "last_bar": _iso(self.bar_ts), "regime": {"side": self.side, "qqq": getattr(self, "qstate", 0),
                                                         "bond": getattr(self, "bstate", 0), "qqq_gap": _f(self.qt.gap),
                                                         "bond_gap": _f(self.bt.gap)},
                "positions": pos, "top_long": top(self.sl), "top_short": top(self.ss),
                "equity": self.equity(), "realized": self.realized, "open_pnl": self.open_pnl(), "fees": self.fees,
                "funding": self.funding, "closed": self.n_closed,
                "win_rate": self.n_wins / self.n_closed if self.n_closed else None,
                "params": self.p.to_dict()}


def _f(x):
    x = float(x)
    return None if x != x or x in (math.inf, -math.inf) else x


def _iso(ts):
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------------ order templates (unsigned)
class OrderTemplates:
    """Pre-built Hyperliquid order actions per coin: asset id (builder dex: 100000 + dex*10000 + index),
    size decimals, IOC limit. Filling one in is a dict copy + 3 field writes. Never signed here."""

    def __init__(self, coins: dict[str, str], factors: dict[str, float], meta: Optional[dict] = None,
                 slip_bps: float = 10.0):
        self.slip = slip_bps * 1e-4
        self.factors = factors
        self.t: dict[str, dict] = {}
        meta = meta or {}
        for tk, coin in coins.items():
            a, szd = meta.get(coin, (None, 2))
            self.t[tk] = {"coin": coin, "a": a, "szDecimals": szd,
                          "order": {"a": a, "b": True, "p": "0", "s": "0", "r": False, "t": {"limit": {"tif": "Ioc"}}}}

    @staticmethod
    def fetch_meta(coins) -> dict:
        from .feeds.hyperliquid import hl_post
        dexes = hl_post({"type": "perpDexs"})
        dex_ix = {d["name"]: i for i, d in enumerate(dexes) if d}
        out = {}
        for dex in sorted({c.split(":")[0] for c in coins if ":" in c}):
            try:
                u = hl_post({"type": "meta", "dex": dex})["universe"]
            except Exception:
                continue
            for i, x in enumerate(u):
                out[x["name"]] = (100000 + dex_ix.get(dex, 0) * 10000 + i, int(x["szDecimals"]))
        return out

    def fill(self, ticker: str, is_buy: bool, shares: float, px: float) -> dict:
        """shares/px in stock-equivalent units -> perp size and price."""
        tp = self.t[ticker]
        f = self.factors.get(ticker, 1.0)
        perp_px = px / f
        lim = perp_px * (1 + self.slip if is_buy else 1 - self.slip)
        o = dict(tp["order"])
        o["b"] = is_buy
        o["p"] = f"{float(f'{lim:.5g}'):g}"                       # <= 5 significant figures
        o["s"] = f"{round(abs(shares) * f, tp['szDecimals']):.{tp['szDecimals']}f}"
        return {"type": "order", "orders": [o], "grouping": "na"}


def sign_and_send(action: dict):
    raise RuntimeError("real orders are disabled: no wallet key, no signer, paper only")


# ------------------------------------------------------------------ batched journal writer
class JournalWriter(threading.Thread):
    """All SQLite I/O lives here; the event loop only does queue.put_nowait."""

    def __init__(self, path: str, every_s: float = 1.0):
        super().__init__(name="journal", daemon=True)
        from .journal import SCHEMA
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.q: queue.SimpleQueue = queue.SimpleQueue()
        self.every = every_s
        self.kv_latest: dict = {}
        self.requests: dict = {}
        self._stop = threading.Event()
        self.start()

    def put(self, kind, payload):
        self.q.put_nowait((kind, payload))

    def kv(self, k, v):
        self.kv_latest[k] = v        # only the latest value matters

    def run(self):
        while not self._stop.is_set():
            time.sleep(self.every)
            self.flush()

    def flush(self):
        rows = []
        try:
            while True:
                rows.append(self.q.get_nowait())
        except queue.Empty:
            pass
        kv, self.kv_latest = self.kv_latest, {}
        if not rows and not kv:
            return
        cur = self.db.cursor()
        for kind, d in rows:
            if kind == "trade":
                cur.execute("INSERT INTO trades(ts,ticker,data) VALUES(?,?,?)", (d["closed"], d["ticker"], json.dumps(d)))
            elif kind == "equity":
                cur.execute("INSERT OR REPLACE INTO equity VALUES(?,?,?,?)", d)
            elif kind == "order":
                cur.execute("INSERT INTO decisions(ts,reason,levels,target_qty,diag) VALUES(?,?,?,?,?)",
                            (d["ts"], d["action"], 0, 0, json.dumps(d, default=str)))
        for k, v in kv.items():
            cur.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v, default=str)))
        self.db.commit()
        r = self.db.execute("SELECT v FROM kv WHERE k='clock_request'").fetchone()
        if r:
            self.requests["clock"] = json.loads(r[0])
            self.db.execute("DELETE FROM kv WHERE k='clock_request'")
            self.db.commit()

    def stop(self):
        self._stop.set()
        self.flush()


# ------------------------------------------------------------------ latency recorder
class Lat:
    def __init__(self, n=5000):
        self.d = {k: deque(maxlen=n) for k in ("msg_us", "bar_us", "signal_us", "sent_us", "exch_lag_ms")}

    def add(self, k, v):
        self.d[k].append(v)

    def summary(self):
        out = {}
        for k, v in self.d.items():
            if v:
                a = np.fromiter(v, float)
                out[k] = {"p50": float(np.percentile(a, 50)), "p99": float(np.percentile(a, 99)),
                          "max": float(a.max()), "n": len(a)}
        return out


# ------------------------------------------------------------------ engine
class TickEngine:
    def __init__(self, names: list[str], coin_of: dict[str, str], factors: dict[str, float], rules: dict,
                 journal_path: Optional[str] = "state/tick_paper.db", active: str = "1000T",
                 capital: float = 500_000.0, costs: Optional[Costs] = None, templates: Optional[OrderTemplates] = None):
        self.names = names
        self.costs = costs or Costs.perps()
        self.factor = np.array([factors.get(t, 1.0) for t in names])
        self.fq, self.fb = factors.get("QQQ", 1.0), factors.get("TLT", 1.0)
        self.idx = {coin_of[t]: i for i, t in enumerate(names) if t in coin_of}
        self.P = np.full(len(names), np.nan)          # stock-equivalent last prices
        self.q = math.nan
        self.bond = math.nan
        self.books: dict[str, TickBook] = {}
        for clock, r in rules.items():
            p = BCParams(**{k: v for k, v in r["params"].items() if k in BCParams.__dataclass_fields__})
            self.books[clock] = TickBook(int(clock.rstrip("T")), p, names, self.costs, r.get("off_confirm", 0),
                                         capital=capital)
        self.active = active if active in self.books else next(iter(self.books))
        self.lat = Lat()
        self.orders: Optional[asyncio.Queue] = None
        self.templates = templates
        self.journal = JournalWriter(journal_path) if journal_path else None
        self.trades_seen = 0
        self.msgs = 0
        self.bar_times = {k: None for k in self.books}
        self.t0 = time.time()
        self.paper_orders: deque = deque(maxlen=200)
        self.ofi: dict = {}             # signed trade flow per coin within the current bar (logged)
        self.ws_state = "init"
        self.rtt: dict = {}

    # ---- warm-up from candle proxy bars ---------------------------------------
    def warm(self, clock: str, bars) -> None:
        """bars: DataFrame of stock-equivalent closes (columns incl. QQQ, TLT) on that clock."""
        book = self.books[clock]
        cols = [c for c in self.names]
        P = bars.reindex(columns=cols).to_numpy(float)
        Q, B = bars["QQQ"].to_numpy(float), bars["TLT"].ffill().to_numpy(float)
        ts = bars.index.astype("int64") // 10 ** 9
        for i in range(len(bars)):
            book.on_bar(P[i], Q[i], B[i], float(ts[i]), trade=False)
        if len(bars):
            self.P = np.where(np.isfinite(P[-1]), P[-1], self.P)
            self.q, self.bond = Q[-1], B[-1]

    # ---- hot path ------------------------------------------------------------------
    def on_trades(self, data: list, t_recv: int):
        """data: Hyperliquid `trades` payload (list of {coin, px, sz, side, time, tid})."""
        self.msgs += 1
        for tr in data:
            coin = tr["coin"]
            px = float(tr["px"])
            self.trades_seen += 1
            if coin == CLOCK_COIN:
                self.q = px * self.fq
                self.lat.add("exch_lag_ms", time.time() * 1000 - tr["time"])
                for clock, book in self.books.items():
                    book.count += 1
                    if book.count % book.n == 0:
                        self._bar(clock, book, t_recv)
            elif coin == BOND_COIN:
                self.bond = px * self.fb
            else:
                j = self.idx.get(coin)
                if j is not None:
                    self.P[j] = px * self.factor[j]
                    self.ofi[coin] = self.ofi.get(coin, 0.0) + (float(tr["sz"]) if tr["side"] == "B" else -float(tr["sz"]))
        self.lat.add("msg_us", (time.perf_counter_ns() - t_recv) / 1e3)

    def _bar(self, clock, book, t_recv):
        now = time.time()
        last = self.bar_times[clock]
        dt = (now - last) / (365 * 86400) if last else 0.0
        self.bar_times[clock] = now
        intents = book.on_bar(self.P.copy(), self.q, self.bond, now, dt_years=dt)
        t_sig = time.perf_counter_ns()
        self.lat.add("bar_us", (t_sig - t_recv) / 1e3)
        for it in intents:
            if clock == self.active and self.orders is not None:
                self.orders.put_nowait((it, clock, t_recv, t_sig))
            if it[0] == "close" and self.journal:
                self.journal.put("trade", book.last_trade)
        if self.journal:
            self.journal.put("equity", (datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="milliseconds") + f"|{clock}",
                                        book.equity(), 0.0, 0.0))
        if clock == "100T":
            self.ofi = {}

    # ---- order path (async, paper) -----------------------------------------------------
    async def order_worker(self):
        while True:
            it, clock, t_recv, t_sig = await self.orders.get()
            action, j, side, qs, qh, px, qpx, reason = it
            t = self.names[j]
            legs = []
            if self.templates:
                legs = [self.templates.fill(t, qs > 0, qs, px), self.templates.fill("QQQ", qh > 0, qh, qpx)]
            # paper broker: immediate fill at the last trade price (costs are charged in the book)
            t_sent = time.perf_counter_ns()
            self.lat.add("signal_us", (t_sig - t_recv) / 1e3)
            self.lat.add("sent_us", (t_sent - t_recv) / 1e3)
            rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "clock": clock, "action": action,
                   "ticker": t, "stock_shares": float(qs), "qqq_shares": float(qh), "px": px, "qqq_px": qpx,
                   "reason": reason, "hl_actions": legs, "signed": False,
                   "latency_us": {"signal": (t_sig - t_recv) / 1e3, "sent": (t_sent - t_recv) / 1e3}}
            self.paper_orders.append(rec)
            if self.journal:
                self.journal.put("order", rec)

    # ---- publish (1 Hz, off the hot path) ----------------------------------------------
    def snapshot(self) -> dict:
        books = {k: b.view(self.P, self.q) for k, b in self.books.items()}
        a = books[self.active]
        return {"strategy": "tick_bc", "asof": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "active": self.active, "books": books, "capital": a and self.books[self.active].capital,
                "equity": a["equity"], "positions": a["positions"], "latency": self.lat.summary(),
                "rtt": self.rtt, "feed": {"state": self.ws_state, "msgs": self.msgs, "trades": self.trades_seen,
                                          "uptime_s": time.time() - self.t0,
                                          "trades_per_min": self.trades_seen / max(1e-9, (time.time() - self.t0) / 60)},
                "orders": list(self.paper_orders)[-30:],
                "betas": self.books[self.active].board.board(self.books[self.active].lastp, self.q),
                "ofi": dict(sorted(self.ofi.items(), key=lambda x: -abs(x[1]))[:10]),
                "sizing": "1 share stock : 1 share QQQ (stock-equivalent; perp size = shares x factor)",
                "paper_only": True}

    async def publisher(self, every=1.0):
        while True:
            await asyncio.sleep(every)
            if self.journal:
                self.journal.kv("perp_live", self.snapshot())
                req = self.journal.requests.pop("clock", None)
                if req in self.books:
                    log.info("active clock -> %s", req)
                    self.active = req

    # ---- websocket --------------------------------------------------------------------
    async def run(self, coins: list[str], seconds: Optional[float] = None):
        import websockets
        self.orders = asyncio.Queue()
        tasks = [asyncio.create_task(self.order_worker()), asyncio.create_task(self.publisher())]
        stop_at = time.time() + seconds if seconds else None
        try:
            while stop_at is None or time.time() < stop_at:
                try:
                    async with websockets.connect(WS, ping_interval=20, max_queue=None, compression=None) as ws:
                        for c in coins:
                            await ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "trades", "coin": c}}))
                        self.ws_state = "connected"
                        first = set()
                        while stop_at is None or time.time() < stop_at:
                            try:
                                msg = await asyncio.wait_for(ws.recv(), timeout=5)
                            except asyncio.TimeoutError:
                                continue
                            t_recv = time.perf_counter_ns()
                            d = _loads(msg)
                            if d.get("channel") != "trades":
                                continue
                            data = d["data"]
                            c0 = data[0]["coin"] if data else None
                            if c0 not in first:          # skip the snapshot sent on subscribe
                                first.add(c0)
                                continue
                            self.on_trades(data, t_recv)
                except (OSError, Exception) as e:          # reconnect on any socket error
                    if stop_at is not None and time.time() >= stop_at:
                        break
                    self.ws_state = f"reconnecting: {type(e).__name__}"
                    log.warning("ws error %s; reconnecting", e)
                    await asyncio.sleep(1)
        finally:
            for t in tasks:
                t.cancel()
            if self.journal:
                self.journal.kv("perp_live", self.snapshot())
                self.journal.stop()


# ------------------------------------------------------------------ network RTT
def measure_rtt(n: int = 30) -> dict:
    """POST /info round trips (keep-alive connection) and websocket ping round trips to Hyperliquid."""
    import http.client
    import ssl
    out = {}
    conn = http.client.HTTPSConnection("api.hyperliquid.xyz", context=ssl.create_default_context(), timeout=10)
    body = json.dumps({"type": "allMids", "dex": "xyz"})
    ts = []
    for _ in range(n + 1):
        t = time.perf_counter()
        conn.request("POST", "/info", body, {"Content-Type": "application/json"})
        conn.getresponse().read()
        ts.append((time.perf_counter() - t) * 1000)
    conn.close()
    a = np.array(ts[1:])
    out["rest_info_ms"] = {"p50": float(np.median(a)), "p99": float(np.percentile(a, 99)), "min": float(a.min()), "n": n}

    async def ping():
        import websockets
        async with websockets.connect(WS, compression=None) as ws:
            r = []
            for _ in range(n):
                t = time.perf_counter()
                await (await ws.ping())
                r.append((time.perf_counter() - t) * 1000)
            return r
    try:
        b = np.array(asyncio.run(ping()))
        out["ws_ping_ms"] = {"p50": float(np.median(b)), "p99": float(np.percentile(b, 99)), "min": float(b.min()), "n": n}
    except Exception as e:
        out["ws_ping_ms"] = {"error": str(e)}
    out["asof"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return out


# ------------------------------------------------------------------ entry point
def load_rules(path: str = "config/tick_rules.json") -> dict:
    r = json.load(open(ROOT / path if not Path(path).is_absolute() else path))
    return {f"{k}T": v for k, v in r.items() if k.isdigit()}


def build(active: str = "1000T", journal: str = "state/tick_paper.db", rules_path: str = "config/tick_rules.json",
          warm: bool = True, templates: bool = True) -> tuple[TickEngine, list[str]]:
    import pandas as pd
    from .tickbars import bars_from_candles
    U = json.load(open(ROOT / "config/perp_universe.json"))
    fac = json.load(open(ROOT / "data/ticks/factors.json"))["factors"]
    rules = load_rules(rules_path)
    src = {"100T": "1m", "1000T": "15m"}
    panels = {k: pd.read_csv(ROOT / f"data/ticks/candles_{src.get(k, '5m')}.csv.gz", index_col=0, parse_dates=True)
              for k in rules}
    first = next(iter(panels.values()))
    names = [c for c in first.columns if not c.endswith("__n") and c not in ("QQQ", "TLT", "IEF", "SPY")
             and c in U["map"] and c not in U.get("watch_only", [])]
    coin_of = {t: U["map"][t] for t in names + ["QQQ", "TLT"]}
    tpl = None
    if templates:
        try:
            tpl = OrderTemplates(coin_of, fac, OrderTemplates.fetch_meta(coin_of.values()))
        except Exception as e:
            log.warning("order templates without exchange meta: %s", e)
            tpl = OrderTemplates(coin_of, fac)
    eng = TickEngine(names, coin_of, fac, rules, journal, active, templates=tpl)
    if warm:
        for k, df in panels.items():
            eng.warm(k, bars_from_candles(df, int(k.rstrip("T")), factors=fac))
    if eng.journal:
        eng.journal.kv("meta", {"engine": "tick_live", "rules": rules, "names": len(names), "active": eng.active,
                                "limits": {"kill_file": "KILL"}})
    return eng, sorted(set(coin_of.values()))
