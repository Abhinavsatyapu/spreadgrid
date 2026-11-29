"""Durable state for hosts without a persistent disk (Render free plan wipes the filesystem on every
sleep / redeploy).

The engine keeps writing to its local SQLite journal (fast, the dashboard reads it). When
DATABASE_URL (any Postgres, e.g. a free Neon database) is set, a PgMirror
  * on start-up restores the engine's state, trade log and equity curve from Postgres into the
    fresh SQLite file, BEFORE the engine reads it, and
  * every `every_s` seconds (and on every closed trade and on shutdown) upserts the state keys and
    appends new trades / equity marks to Postgres from a background thread, so the price loop
    never waits on the network.
Nothing secret is stored; the URL comes from the environment only.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Optional

from .journal import Journal

log = logging.getLogger("spreadgrid.persist")

STATE_KEYS = ("perp_state", "book", "calibration", "gate", "ml_guard", "ml_shadow", "risk")
DDL = """
CREATE TABLE IF NOT EXISTS sg_kv(ns TEXT, k TEXT, v TEXT, updated TIMESTAMPTZ DEFAULT now(), PRIMARY KEY(ns, k));
CREATE TABLE IF NOT EXISTS sg_trades(ns TEXT, local_id BIGINT, ts TEXT, ticker TEXT, data TEXT, PRIMARY KEY(ns, local_id));
CREATE TABLE IF NOT EXISTS sg_equity(ns TEXT, ts TEXT, equity DOUBLE PRECISION, gross DOUBLE PRECISION,
  net DOUBLE PRECISION, PRIMARY KEY(ns, ts));
"""


class PgMirror:
    def __init__(self, url: str, ns: str = "perp_live", every_s: float = 30.0, keys=STATE_KEYS):
        import psycopg
        self.url, self.ns, self.every_s, self.keys = url, ns, every_s, tuple(keys)
        self.conn = psycopg.connect(url, autocommit=True, connect_timeout=10)
        with self.conn.cursor() as c:
            c.execute(DDL)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._kick = threading.Event()
        self.last_trade_id = 0
        self.last_equity_ts = ""
        self.pushes = 0

    @staticmethod
    def from_env(ns: str = "perp_live") -> Optional["PgMirror"]:
        url = os.environ.get("DATABASE_URL") or os.environ.get("SPREADGRID_DATABASE_URL")
        if not url:
            return None
        try:
            return PgMirror(url, ns)
        except Exception as e:                      # never block trading on the mirror
            log.error("Postgres mirror disabled (%s); state will NOT survive a restart", type(e).__name__)
            return None

    # ------------------------------------------------------------------ restore
    def restore(self, j: Journal) -> dict:
        with self.conn.cursor() as c:
            c.execute("SELECT k, v FROM sg_kv WHERE ns=%s", (self.ns,))
            kv = c.fetchall()
            c.execute("SELECT local_id, ts, ticker, data FROM sg_trades WHERE ns=%s ORDER BY local_id", (self.ns,))
            trades = c.fetchall()
            c.execute("SELECT ts, equity, gross, net FROM sg_equity WHERE ns=%s ORDER BY ts DESC LIMIT 20000", (self.ns,))
            eq = c.fetchall()
        j.batch = True
        for k, v in kv:
            j._x("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, v))
        have = {r[0] for r in j.db.execute("SELECT id FROM trades").fetchall()} if j.enabled else set()
        for lid, ts, tk, data in trades:
            if lid not in have:
                j._x("INSERT INTO trades(id,ts,ticker,data) VALUES(?,?,?,?)", (lid, ts, tk, data))
        for ts, e, g, n in eq:
            j._x("INSERT OR REPLACE INTO equity VALUES(?,?,?,?)", (ts, e, g, n))
        j.commit()
        j.batch = False
        self.last_trade_id = max([t[0] for t in trades], default=0)
        self.last_equity_ts = max([r[0] for r in eq], default="")
        log.info("restored from Postgres: %d state keys, %d trades, %d equity marks", len(kv), len(trades), len(eq))
        return {"keys": len(kv), "trades": len(trades), "equity": len(eq)}

    # ------------------------------------------------------------------ push
    def push(self, j: Journal) -> None:
        with self._lock:
            rows = j.db.execute(f"SELECT k, v FROM kv WHERE k IN ({','.join('?' * len(self.keys))})", self.keys).fetchall()
            tr = j.db.execute("SELECT id, ts, ticker, data FROM trades WHERE id > ? ORDER BY id", (self.last_trade_id,)).fetchall()
            eq = j.db.execute("SELECT ts, equity, gross, net FROM equity WHERE ts > ? ORDER BY ts", (self.last_equity_ts,)).fetchall()
            with self.conn.cursor() as c:
                with self.conn.transaction():
                    c.executemany("INSERT INTO sg_kv(ns,k,v,updated) VALUES(%s,%s,%s,now()) ON CONFLICT(ns,k) "
                                  "DO UPDATE SET v=EXCLUDED.v, updated=now()", [(self.ns, k, v) for k, v in rows])
                    if tr:
                        c.executemany("INSERT INTO sg_trades VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                                      [(self.ns, i, ts, tk, d) for i, ts, tk, d in tr])
                    if eq:
                        c.executemany("INSERT INTO sg_equity VALUES(%s,%s,%s,%s,%s) ON CONFLICT(ns,ts) DO UPDATE "
                                      "SET equity=EXCLUDED.equity", [(self.ns, *r) for r in eq])
            if tr:
                self.last_trade_id = tr[-1][0]
            if eq:
                self.last_equity_ts = eq[-1][0]
            self.pushes += 1

    def kick(self) -> None:
        """Ask the background thread to push now (e.g. right after a trade closed)."""
        self._kick.set()

    def start(self, j: Journal) -> None:
        def loop():
            while not self._stop.is_set():
                self._kick.wait(self.every_s)
                self._kick.clear()
                try:
                    self.push(j)
                except Exception as e:
                    log.warning("Postgres push failed (%s); retrying", type(e).__name__)
                    try:
                        import psycopg
                        self.conn = psycopg.connect(self.url, autocommit=True, connect_timeout=10)
                    except Exception:
                        pass
        threading.Thread(target=loop, name="pg-mirror", daemon=True).start()

    def close(self, j: Optional[Journal] = None) -> None:
        self._stop.set()
        self._kick.set()
        if j is not None:
            try:
                self.push(j)
            except Exception as e:
                log.warning("final Postgres push failed: %s", type(e).__name__)
        try:
            self.conn.close()
        except Exception:
            pass
