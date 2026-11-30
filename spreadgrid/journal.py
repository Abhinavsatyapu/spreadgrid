"""Durable SQLite journal: every order, fill, decision and equity mark.

Used for crash recovery (strategy state + open orders), reconciliation and the
audit trail. WAL mode so a dashboard can read while the engine writes.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional

from .models import Fill, Order

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders(client_id TEXT PRIMARY KEY, ts TEXT, symbol TEXT, side TEXT,
  qty INT, type TEXT, limit_px REAL, status TEXT, filled INT, avg_px REAL, tag TEXT,
  parent TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS fills(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, client_id TEXT,
  symbol TEXT, side TEXT, qty INT, price REAL, commission REAL);
CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, reason TEXT,
  levels INT, target_qty INT, diag TEXT);
CREATE TABLE IF NOT EXISTS equity(ts TEXT PRIMARY KEY, equity REAL, gross REAL, net REAL);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, ticker TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS signals(ts TEXT PRIMARY KEY, target_px REAL, hedge_px REAL, z REAL, beta REAL,
  half_life REAL, corr REAL, regime TEXT, levels INT, stock_bond_corr REAL);
"""


class Journal:
    def __init__(self, path: Optional[str]):
        self.enabled = bool(path)
        if not self.enabled:
            return
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def _x(self, sql, args=()):
        if self.enabled:
            self.db.execute(sql, args)
            if not self.batch:
                self.db.commit()

    batch = False      # replay mode: commit once at the end

    def commit(self) -> None:
        if self.enabled:
            self.db.commit()

    def order(self, o: Order, ts: datetime) -> None:
        self._x("INSERT OR REPLACE INTO orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (o.client_id, str(ts), o.symbol, o.side.value, o.qty, o.order_type.value,
                 o.limit_price, o.status.value, o.filled_qty, o.avg_fill_price, o.tag,
                 o.parent_id, o.reject_reason))

    def fill(self, f: Fill) -> None:
        self._x("INSERT INTO fills(ts,client_id,symbol,side,qty,price,commission) VALUES(?,?,?,?,?,?,?)",
                (str(f.ts), f.client_id, f.symbol, f.side.value, f.qty, f.price, f.commission))

    def decision(self, ts, reason, levels, target_qty, diag) -> None:
        self._x("INSERT INTO decisions(ts,reason,levels,target_qty,diag) VALUES(?,?,?,?,?)",
                (str(ts), reason, levels, target_qty, json.dumps(diag, default=str)))

    def mark(self, ts, equity, gross, net) -> None:
        self._x("INSERT OR REPLACE INTO equity VALUES(?,?,?,?)", (str(ts), equity, gross, net))

    def signal(self, ts, tpx, hpx, diag: dict, levels: int) -> None:
        f = lambda k: (lambda v: None if v is None or v != v or v in (float("inf"), float("-inf")) else float(v))(diag.get(k))
        self._x("INSERT OR REPLACE INTO signals VALUES(?,?,?,?,?,?,?,?,?,?)",
                (str(ts), tpx, hpx, f("z"), f("beta"), f("half_life"), f("corr"), diag.get("regime"),
                 levels, f("stock_bond_corr")))

    def trade(self, d: dict) -> None:
        """Append one closed trade (the durable trade log; mirrored to Postgres when configured)."""
        self._x("INSERT INTO trades(ts,ticker,data) VALUES(?,?,?)",
                (str(d.get("closed", "")), d.get("ticker", ""), json.dumps(d, default=str)))

    def trades(self, limit: int = 1000, after_id: int = 0) -> list[dict]:
        if not self.enabled:
            return []
        rows = self.db.execute("SELECT id, data FROM trades WHERE id > ? ORDER BY id DESC LIMIT ?",
                               (after_id, limit)).fetchall()
        return [{**json.loads(d), "_id": i} for i, d in reversed(rows)]

    def put(self, k: str, v) -> None:
        self._x("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v, default=str)))

    def get(self, k: str, default=None):
        if not self.enabled:
            return default
        r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default
