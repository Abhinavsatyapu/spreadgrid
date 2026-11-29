"""Dashboard server — stdlib only, reads the engines' SQLite journals (WAL, read-only).

    python -m spreadgrid dashboard --db state/mu_qqq.db,state/amd_qqq.db --port 8080

Auth: set DASH_USER / DASH_PASSWORD (HTTP Basic). Without them the server binds to
127.0.0.1 only. Controls (kill switch, resume) write to the journal / kill file; the
engine picks them up on its next loop — the dashboard never places orders itself.
"""
from __future__ import annotations

import base64
import glob
import hmac
import json
import logging
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd

log = logging.getLogger("spreadgrid.dashboard")
HERE = Path(__file__).parent


def _ro(db: str) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def _rows(c, sql, args=()):
    return [dict(r) for r in c.execute(sql, args).fetchall()]


def _thin(rows: list, n: int) -> list:
    if len(rows) <= n:
        return rows
    step = len(rows) / n
    return [rows[int(i * step)] for i in range(n)] + [rows[-1]]


def snapshot(db: str, results_dir: str = "results", points: int = 1500) -> dict:
    c = _ro(db)
    kv = {r["k"]: json.loads(r["v"]) for r in _rows(c, "SELECT k, v FROM kv")}
    meta = kv.get("meta", {})
    eq = _rows(c, "SELECT ts, equity, gross, net FROM equity ORDER BY ts")
    sig = _rows(c, "SELECT * FROM signals ORDER BY ts")
    kill = meta.get("limits", {}).get("kill_file", "KILL")
    out = {
        "db": os.path.basename(db), "meta": meta, "risk": kv.get("risk", {}), "book": kv.get("book", {}),
        "strategy": kv.get("strategy_state", {}), "kill_active": os.path.exists(kill),
        "reset_requested": kv.get("reset_request"),
        "equity": _thin(eq, points), "signals": _thin(sig, points),
        "orders": _rows(c, "SELECT * FROM orders ORDER BY ts DESC LIMIT 200"),
        "fills": _rows(c, "SELECT * FROM fills ORDER BY id DESC LIMIT 200"),
        "decisions": _rows(c, "SELECT ts, reason, levels, target_qty FROM decisions ORDER BY id DESC LIMIT 200"),
        "counts": {"orders": c.execute("SELECT COUNT(*) FROM orders").fetchone()[0],
                   "fills": c.execute("SELECT COUNT(*) FROM fills").fetchone()[0],
                   "rejects": c.execute("SELECT COUNT(*) FROM orders WHERE status='REJECTED'").fetchone()[0]},
    }
    c.close()
    out["scan"] = latest_scan(results_dir)
    out["backtests"] = load_backtests(results_dir)
    return out


def snapshot_multi(db: str, results_dir: str = "results") -> dict:
    c = _ro(db)
    kv = {r["k"]: json.loads(r["v"]) for r in _rows(c, "SELECT k, v FROM kv")}
    c.close()
    track = os.path.join(results_dir, "multi_book.json")
    return {"meta": kv.get("meta", {}), "live": kv.get("live", {}), "state": kv.get("multi_state", {}),
            "gate": kv.get("gate", {}), "track": json.load(open(track)) if os.path.exists(track) else {}}


def latest_scan(results_dir: str) -> dict:
    files = sorted(glob.glob(os.path.join(results_dir, "scan_*.csv")), key=os.path.getmtime)
    res = {}
    for f in files:
        iv = Path(f).stem.replace("scan_", "")
        df = pd.read_csv(f)
        res[iv] = json.loads(df.to_json(orient="records"))
    return res


def load_backtests(results_dir: str) -> list:
    f = os.path.join(results_dir, "intraday_study.json")
    return json.load(open(f)) if os.path.exists(f) else []


class Handler(BaseHTTPRequestHandler):
    dbs: list[str] = []
    results_dir = "results"
    user = os.environ.get("DASH_USER", "")
    password = os.environ.get("DASH_PASSWORD", "")

    def log_message(self, fmt, *a):
        log.debug(fmt, *a)

    def _auth(self) -> bool:
        if not self.password:
            return True
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                u, _, p = base64.b64decode(h[6:]).decode().partition(":")
                if hmac.compare_digest(u, self.user) and hmac.compare_digest(p, self.password):
                    return True
            except Exception:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="SpreadGrid"')
        self.end_headers()
        return False

    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _db(self, q) -> str | None:
        name = (q.get("db") or [""])[0]
        for d in self.dbs:
            if os.path.basename(d) == name or not name:
                return d
        return None

    def do_GET(self):
        if self.path == "/healthz":
            return self._send(200, {"ok": True})
        if not self._auth():
            return
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/" and any("perp" in os.path.basename(d) for d in self.dbs):
            self.send_response(302)
            self.send_header("Location", "/live")
            self.end_headers()
            return
        if u.path in ("/", "/index.html"):
            return self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/portal":
            self.send_response(302); self.send_header("Location", "/portal/"); self.end_headers(); return
        if u.path.startswith("/portal/"):
            root = (HERE.parents[1] / "dashboards").resolve()
            rel = u.path[len("/portal/"):].strip("/")
            f = (root / rel).resolve()
            if f.is_dir():
                f = f / "index.html"
            if root not in f.parents and f != root / "index.html" or not f.is_file() or f.suffix != ".html":
                return self._send(404, {"error": "not found"})
            return self._send(200, f.read_bytes(), "text/html; charset=utf-8")
        if u.path in ("/live", "/live.html"):
            return self._send(200, (HERE / "live.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/live":
            db = self._db(q)
            if not db or not os.path.exists(db):
                return self._send(404, {"error": "unknown or missing db"})
            c = _ro(db)
            kv = {r["k"]: json.loads(r["v"]) for r in _rows(c, "SELECT k, v FROM kv")}
            eq = _thin(_rows(c, "SELECT ts, equity FROM equity ORDER BY ts"), 1500)
            c.close()
            return self._send(200, {"live": kv.get("perp_live", {}), "gate": kv.get("gate", {}),
                                    "calibration": kv.get("calibration", {}), "equity": eq,
                                    "kill_active": os.path.exists("KILL")})
        if u.path in ("/multi", "/multi.html"):
            return self._send(200, (HERE / "multi.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/multi":
            db = self._db(q)
            if not db or not os.path.exists(db):
                return self._send(404, {"error": "unknown or missing db"})
            return self._send(200, snapshot_multi(db, self.results_dir))
        if u.path == "/api/books":
            return self._send(200, [os.path.basename(d) for d in self.dbs if os.path.exists(d)])
        if u.path == "/api/snapshot":
            db = self._db(q)
            if not db or not os.path.exists(db):
                return self._send(404, {"error": "unknown or missing db"})
            try:
                return self._send(200, snapshot(db, self.results_dir))
            except sqlite3.Error as e:
                return self._send(503, {"error": f"journal busy: {e}"})
        if u.path == "/healthz":
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._auth():
            return
        u = urlparse(self.path)
        q = parse_qs(u.query)
        db = self._db(q)
        if not db:
            return self._send(404, {"error": "unknown db"})
        c = sqlite3.connect(db)
        meta = json.loads((c.execute("SELECT v FROM kv WHERE k='meta'").fetchone() or ["{}"])[0])
        kill = meta.get("limits", {}).get("kill_file", "KILL")
        if u.path == "/api/kill":
            Path(kill).touch()
            log.critical("KILL switch engaged from dashboard")
            res = {"kill_active": True}
        elif u.path == "/api/unkill":
            if os.path.exists(kill):
                os.remove(kill)
            res = {"kill_active": False}
        elif u.path == "/api/reset":
            c.execute("INSERT OR REPLACE INTO kv VALUES('reset_request', ?)", (json.dumps(True),))
            c.commit()
            res = {"reset_requested": True}
        else:
            c.close()
            return self._send(404, {"error": "not found"})
        c.close()
        self._send(200, res)


def serve(dbs: list[str], port: int = 8080, results_dir: str = "results", host: str | None = None):
    Handler.dbs = dbs
    Handler.results_dir = results_dir
    if host is None:
        host = "0.0.0.0" if Handler.password else "127.0.0.1"
    if not Handler.password and host != "127.0.0.1":
        raise SystemExit("refusing to expose the dashboard without DASH_PASSWORD")
    srv = ThreadingHTTPServer((host, port), Handler)
    log.info("dashboard on http://%s:%d  books=%s  auth=%s", host, port, dbs, bool(Handler.password))
    return srv
