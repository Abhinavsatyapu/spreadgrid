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


# ---------------------------------------------------------------------------------------------
# grid-live (anchored pair grids) journal mirror: same idea, the grid journal's own schema.
GRID_DDL = """
CREATE TABLE IF NOT EXISTS sg_grid_kv(ns TEXT, k TEXT, v TEXT, updated TIMESTAMPTZ DEFAULT now(), PRIMARY KEY(ns, k));
CREATE TABLE IF NOT EXISTS sg_grid_trades(ns TEXT, id BIGINT, ts TEXT, data TEXT, PRIMARY KEY(ns, id));
CREATE TABLE IF NOT EXISTS sg_grid_equity(ns TEXT, ts TEXT, book TEXT, equity DOUBLE PRECISION, PRIMARY KEY(ns, ts, book));
CREATE TABLE IF NOT EXISTS sg_grid_bars(ns TEXT, ts TEXT, data TEXT, PRIMARY KEY(ns, ts));
"""
GRID_CONFIG_KEY = "__grid_pairs_config__"


class GridPgMirror:
    """Mirror of state/grid_paper.db (+ config/grid_pairs.json) to Postgres for disk-less hosts.

    restore(path) runs before the engine opens the journal; start(path) pushes from a background thread
    with its own SQLite connection, so the websocket/bar loop never waits on the network."""

    def __init__(self, url: str, ns: str = "grid_paper", every_s: float = 30.0, bars_keep: int = 5000):
        import psycopg
        self.url, self.ns, self.every_s, self.bars_keep = url, ns, every_s, bars_keep
        self.conn = psycopg.connect(url, autocommit=True, connect_timeout=10)
        with self.conn.cursor() as c:
            c.execute(GRID_DDL)
        self._stop = threading.Event()
        self.last_trade_id, self.last_equity_ts, self.last_bar_ts = 0, "", ""
        self.cfg_mtime = None
        self.pushes = 0

    @staticmethod
    def from_env(ns: str = "grid_paper") -> Optional["GridPgMirror"]:
        url = os.environ.get("DATABASE_URL") or os.environ.get("SPREADGRID_DATABASE_URL")
        if not url:
            return None
        try:
            return GridPgMirror(url, ns)
        except Exception as e:  # noqa: BLE001
            log.error("grid Postgres mirror disabled (%s); state will NOT survive a restart", type(e).__name__)
            return None

    def restore(self, path: str) -> dict:
        import sqlite3
        from pathlib import Path
        from . import grid_config
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.conn.cursor() as c:
            c.execute("SELECT k, v FROM sg_grid_kv WHERE ns=%s", (self.ns,)); kv = c.fetchall()
            c.execute("SELECT id, ts, data FROM sg_grid_trades WHERE ns=%s ORDER BY id", (self.ns,)); tr = c.fetchall()
            c.execute("SELECT ts, book, equity FROM sg_grid_equity WHERE ns=%s ORDER BY ts", (self.ns,)); eq = c.fetchall()
            c.execute("SELECT ts, data FROM sg_grid_bars WHERE ns=%s ORDER BY ts DESC LIMIT %s", (self.ns, self.bars_keep))
            bars = c.fetchall()
        db = sqlite3.connect(path, timeout=30)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY, ts TEXT, data TEXT);
            CREATE TABLE IF NOT EXISTS equity(ts TEXT, book TEXT, equity REAL);
            CREATE TABLE IF NOT EXISTS bars(ts TEXT PRIMARY KEY, data TEXT);
            CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);""")
        cfg_txt = None
        for k, v in kv:
            if k == GRID_CONFIG_KEY:
                cfg_txt = v
            else:
                db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, v))
        db.executemany("INSERT OR IGNORE INTO trades(id,ts,data) VALUES(?,?,?)", tr)
        if eq and not db.execute("SELECT 1 FROM equity LIMIT 1").fetchone():
            db.executemany("INSERT INTO equity VALUES(?,?,?)", eq)
        db.executemany("INSERT OR REPLACE INTO bars VALUES(?,?)", bars)
        db.commit(); db.close()
        # per-pair parameter edits survive redeploys: newer Postgres copy wins over the repo file
        if cfg_txt:
            try:
                pg_cfg = json.loads(cfg_txt)
                cur = grid_config.load() if grid_config.PATH.exists() else {"version": 0}
                if int(pg_cfg.get("version", 0)) > int(cur.get("version", 0)):
                    grid_config.save(pg_cfg)
                    log.info("grid config v%s restored from Postgres", pg_cfg.get("version"))
            except Exception as e:  # noqa: BLE001
                log.warning("grid config restore skipped: %r", e)
        self.last_trade_id = max([t[0] for t in tr], default=0)
        self.last_equity_ts = max([r[0] for r in eq], default="")
        self.last_bar_ts = max([r[0] for r in bars], default="")
        log.info("grid restored from Postgres: %d keys, %d trades, %d equity rows, %d bars", len(kv), len(tr), len(eq), len(bars))
        return {"keys": len(kv), "trades": len(tr), "equity": len(eq), "bars": len(bars), "config": bool(cfg_txt)}

    def push(self, db) -> None:
        from . import grid_config
        kv = db.execute("SELECT k, v FROM kv").fetchall()
        tr = db.execute("SELECT id, ts, data FROM trades WHERE id > ? ORDER BY id", (self.last_trade_id,)).fetchall()
        eq = db.execute("SELECT ts, book, equity FROM equity WHERE ts > ? ORDER BY ts", (self.last_equity_ts,)).fetchall()
        bars = db.execute("SELECT ts, data FROM bars WHERE ts > ? ORDER BY ts", (self.last_bar_ts,)).fetchall()
        cfg_row = []
        try:
            m = grid_config.PATH.stat().st_mtime
            if m != self.cfg_mtime:
                cfg_row = [(self.ns, GRID_CONFIG_KEY, grid_config.PATH.read_text())]
                self.cfg_mtime = m
        except OSError:
            pass
        with self.conn.cursor() as c:
            with self.conn.transaction():
                c.executemany("INSERT INTO sg_grid_kv(ns,k,v,updated) VALUES(%s,%s,%s,now()) ON CONFLICT(ns,k) "
                              "DO UPDATE SET v=EXCLUDED.v, updated=now()", [(self.ns, k, v) for k, v in kv] + cfg_row)
                if tr:
                    c.executemany("INSERT INTO sg_grid_trades VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                                  [(self.ns, *r) for r in tr])
                if eq:
                    c.executemany("INSERT INTO sg_grid_equity VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                                  [(self.ns, *r) for r in eq])
                if bars:
                    c.executemany("INSERT INTO sg_grid_bars VALUES(%s,%s,%s) ON CONFLICT(ns,ts) DO UPDATE SET data=EXCLUDED.data",
                                  [(self.ns, *r) for r in bars])
        if tr:
            self.last_trade_id = tr[-1][0]
        if eq:
            self.last_equity_ts = eq[-1][0]
        if bars:
            self.last_bar_ts = bars[-1][0]
        self.pushes += 1

    def start(self, path: str) -> None:
        def loop():
            import sqlite3
            db = sqlite3.connect(path, timeout=30)
            while not self._stop.wait(self.every_s):
                try:
                    self.push(db)
                except Exception as e:  # noqa: BLE001
                    log.warning("grid Postgres push failed (%s); retrying", type(e).__name__)
                    try:
                        import psycopg
                        self.conn = psycopg.connect(self.url, autocommit=True, connect_timeout=10)
                    except Exception:  # noqa: BLE001
                        pass
        threading.Thread(target=loop, name="grid-pg-mirror", daemon=True).start()
