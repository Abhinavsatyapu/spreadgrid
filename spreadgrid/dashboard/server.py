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


ROOT = HERE.parents[1]


def _clean(o):
    if isinstance(o, float):
        return None if o != o or o in (float("inf"), float("-inf")) else o
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o
_RCACHE: dict = {}


def _jload(p: Path, default=None):
    try:
        return json.loads(p.read_text().replace(": NaN", ": null"))
    except Exception:
        return default


def research_bundle(results_dir: str) -> dict:
    """Everything the research tab shows, cached until one of the files changes."""
    rd = Path(results_dir)
    files = {"final": rd / "final_rules.json", "baselines": rd / "baselines_walkforward.json",
             "ml": rd / "ml_meta.json", "one": rd / "mu_one_to_one.json", "curves": rd / "research_curves.json",
             "gate": rd / "perp_gate.json", "rules": ROOT / "config/live_rules.json",
             "bc": rd / "beta_capture.json", "bc_rules": ROOT / "config/beta_capture_rules.json",
             "universe": ROOT / "config/perp_universe.json"}
    key = tuple((k, f.stat().st_mtime if f.exists() else 0) for k, f in files.items())
    if _RCACHE.get("key") == key:
        return _RCACHE["data"]
    d = {k: _jload(f, {}) for k, f in files.items()}
    for ds in (d.get("bc") or {}).values():           # keep the payload small: drop the 1-share curves
        for v in (ds.get("variants") or {}).values():
            if isinstance(v.get("shares"), dict):
                v["shares"].pop("curve", None)
    one = d.get("one") or {}
    for k in list(one):
        if isinstance(one[k], dict):
            one[k] = {kk: vv for kk, vv in one[k].items() if kk != "trades"}
    from ..vector import Costs
    from dataclasses import asdict
    d["costs"] = {"perps": asdict(Costs.perps()), "equities": asdict(Costs.equities())}
    u = d.pop("universe") or {}
    d["universe"] = {"n_mapped": len([t for t in (u.get("map") or {}) if t != "QQQ"]),
                     "tradeable": len(u.get("tradeable") or []), "watch_only": u.get("watch_only") or [],
                     "dexes": u.get("dexes"), "markets_seen": u.get("markets_seen")}
    _RCACHE.update(key=key, data=d)
    return d


def _gate_view(kvg: dict, filed: dict) -> dict:
    """The engine's own gate (kv) wins; the daily CI file fills in what an older engine did not store."""
    g = kvg if kvg.get("trailing_sharpe") else filed
    return {"asof": g.get("asof") or filed.get("asof"), "trailing_sharpe": g.get("trailing_sharpe", {}),
            "active_days": g.get("active_days") or filed.get("active_days", {}),
            "allowed": kvg.get("allowed") or filed.get("allowed", []), "rules": g.get("rules"),
            "min_sharpe": g.get("min_sharpe", 0.3), "min_active_days": g.get("min_active_days", 756)}


def desk_snapshot(db: str, results_dir: str) -> dict:
    c = _ro(db)
    kv = {r["k"]: json.loads(r["v"]) for r in _rows(c, "SELECT k, v FROM kv")}
    eq = _thin(_rows(c, "SELECT ts, equity, gross, net FROM equity ORDER BY ts"), 1500)
    try:
        trades = [dict(json.loads(r["data"]), id=r["id"]) for r in
                  _rows(c, "SELECT id, data FROM trades ORDER BY id DESC LIMIT 2000")]
    except sqlite3.Error:
        trades = []
    c.close()
    live = kv.get("perp_live", {})
    if not trades:
        trades = list(reversed(live.get("trades") or []))
    gate = _jload(Path(results_dir) / "perp_gate.json", {}) or {}
    reg = _jload(ROOT / "models/registry.json", {}) or {}
    act = next((v for v in reg.get("versions", []) if v.get("version") == reg.get("active")), None)
    mlm = _jload(Path(results_dir) / "ml_meta.json", {}) or {}
    kill = (live.get("risk") or {}).get("kill_file") or "KILL"
    live = dict(live)
    live.pop("trades", None)
    return {"db": os.path.basename(db), "live": live, "equity": eq, "trades": trades,
            "gate": _gate_view(kv.get("gate") or {}, gate),
            "replay": kv.get("replay"),
            "calibration": {"asof": (kv.get("calibration") or {}).get("asof"),
                            "n": len((kv.get("calibration") or {}).get("factors") or {})},
            "ml": {"active": act, "registry_versions": len(reg.get("versions", [])), "study_winner": mlm.get("winner"),
                   "enabled_live": mlm.get("ml_enabled_live"), "guard": kv.get("ml_guard") or (live.get("ml") or {}).get("guard"),
                   "models": {k: {kk: v.get(kk) for kk in ("oos_auc", "precision", "purged_kfold_auc", "take_rate")}
                              for k, v in (mlm.get("models") or {}).items()},
                   "base_rate": mlm.get("base_rate")},
            "kill_active": os.path.exists(kill)}


def tick_snapshot(db: str, results_dir: str) -> dict:
    c = _ro(db)
    kv = {r["k"]: json.loads(r["v"]) for r in _rows(c, "SELECT k, v FROM kv")}
    eq = _rows(c, "SELECT ts, equity FROM equity ORDER BY ts")
    trades = [json.loads(r["data"]) for r in _rows(c, "SELECT data FROM trades ORDER BY id DESC LIMIT 1000")]
    c.close()
    by: dict = {}
    for r in eq:
        ts, _, clock = r["ts"].partition("|")
        by.setdefault(clock or "book", []).append([ts, r["equity"]])
    by = {k: _thin(v, 1500) for k, v in by.items()}
    return {"live": kv.get("perp_live", {}), "meta": kv.get("meta", {}), "equity": by, "trades": list(reversed(trades)),
            "bench": _jload(Path(results_dir) / "latency.json", {})}


def tick_research(results_dir: str) -> dict:
    edge = _jload(Path(results_dir) / "edge_search.json", {}) or {}
    tape = {}
    files = sorted(glob.glob(str(ROOT / "data/ticks/trades_*.csv")))
    if files:
        try:
            df = pd.concat(pd.read_csv(f, usecols=["time_ms", "coin"]) for f in files)
            tape = {"rows": int(len(df)), "clock_trades": int((df["coin"] == "xyz:XYZ100").sum()),
                    "start": str(pd.to_datetime(df["time_ms"].min(), unit="ms"))[:16] + " UTC",
                    "end": str(pd.to_datetime(df["time_ms"].max(), unit="ms"))[:16] + " UTC"}
        except Exception:
            pass
    grid = _jload(Path(results_dir) / "anchored_grid.json", {}) or {}
    for ds in grid.values():
        for v in (ds.get("variants") or {}).values():
            v.pop("picks", None)
    opt = _jload(Path(results_dir) / "grid_optimize.json", {}) or {}
    for ds in opt.values():
        keep = {"base", "full", (ds.get("greedy") or {}).get("key")}
        for k, v in (ds.get("runs") or {}).items():
            v.pop("picks", None)
            if k not in keep:
                v.pop("curve", None)
    return {"edge": edge, "rules": _jload(ROOT / "config/tick_rules.json", {}), "tape": tape, "grid": grid,
            "opt": opt, "forecast": _jload(Path(results_dir) / "beta_forecast.json", {}),
            "grid_rules": _jload(ROOT / "config/grid_rules.json", {})}


_BOARD: dict = {}


def beta_board(db: str | None, top: int = 40) -> dict:
    """Live leaderboard from the tick engine journal; falls back to the 1000-trade proxy bars on disk."""
    if db and os.path.exists(db):
        try:
            c = _ro(db)
            r = c.execute("SELECT v FROM kv WHERE k='perp_live'").fetchone()
            c.close()
            live = json.loads(r[0]) if r else {}
            if live.get("betas", {}).get("rows"):
                return dict(live["betas"], source="live tick engine (" + str(live.get("active")) + " bars)", asof=live.get("asof"))
        except Exception:
            pass
    import time as _t
    if _BOARD.get("t", 0) > _t.time() - 300:
        return _BOARD["v"]
    from ..beta_board import board_from_bars
    from ..tickbars import bars_from_candles
    f = ROOT / "data/ticks/candles_15m.csv.gz"
    if not f.exists():
        return {"rows": [], "error": "no live engine and no proxy candles"}
    df = pd.read_csv(f, index_col=0, parse_dates=True)
    fac = json.loads((ROOT / "data/ticks/factors.json").read_text())["factors"]
    bars = bars_from_candles(df, 1000, factors=fac).drop(columns="_trades")
    names = [c for c in bars.columns if c not in ("QQQ", "TLT", "IEF", "SPY")]
    v = dict(board_from_bars(bars, names, 48, top=top), source="1000-trade proxy bars (no live engine)")
    _BOARD.update(t=_t.time(), v=v)
    return v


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
        b = body if isinstance(body, bytes) else json.dumps(_clean(body), default=str).encode()
        gz = len(b) > 2048 and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if gz:
            import gzip
            b = gzip.compress(b, 5)
        self.send_response(code)
        if gz:
            self.send_header("Content-Encoding", "gzip")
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
        if u.path == "/" and any("tick" in os.path.basename(d) for d in self.dbs):
            self.send_response(302)
            self.send_header("Location", "/tick")
            self.end_headers()
            return
        if u.path in ("/tick", "/tick.html"):
            return self._send(200, (HERE / "tick.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/tick":
            db = next((d for d in self.dbs if "tick" in os.path.basename(d)), None) or self._db(q)
            if not db or not os.path.exists(db):
                return self._send(404, {"error": "no tick journal"})
            try:
                return self._send(200, tick_snapshot(db, self.results_dir))
            except sqlite3.Error as e:
                return self._send(503, {"error": f"journal busy: {e}"})
        if u.path == "/api/betas":
            db = next((d for d in self.dbs if "tick" in os.path.basename(d)), None)
            return self._send(200, beta_board(db))
        if u.path == "/api/tick-research":
            return self._send(200, tick_research(self.results_dir))
        if u.path == "/" and any("perp" in os.path.basename(d) for d in self.dbs):
            self.send_response(302)
            self.send_header("Location", "/desk")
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
        if u.path in ("/desk", "/desk.html"):
            return self._send(200, (HERE / "desk.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/desk":
            db = self._db(q)
            if not db or not os.path.exists(db):
                return self._send(404, {"error": "unknown or missing db"})
            try:
                return self._send(200, desk_snapshot(db, self.results_dir))
            except sqlite3.Error as e:
                return self._send(503, {"error": f"journal busy: {e}"})
        if u.path == "/api/research":
            return self._send(200, research_bundle(self.results_dir))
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
        if u.path == "/api/clock":
            db = next((d for d in self.dbs if "tick" in os.path.basename(d)), db)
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
        elif u.path == "/api/clock":
            clock = (q.get("clock") or [""])[0]
            if clock not in ("100T", "1000T"):
                c.close()
                return self._send(400, {"error": "clock must be 100T or 1000T"})
            c.execute("INSERT OR REPLACE INTO kv VALUES('clock_request', ?)", (json.dumps(clock),))
            c.commit()
            res = {"clock_requested": clock}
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
