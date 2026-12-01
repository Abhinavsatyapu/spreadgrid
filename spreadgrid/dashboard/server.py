"""Dashboard server — stdlib only, reads the engines' SQLite journals (WAL, read-only).

    python -m spreadgrid dashboard --db state/mu_qqq.db,state/amd_qqq.db --port 8080

Auth: HTTP Basic with two logins from the environment (never from the repo):
  admin  + SG_ADMIN_PASSWORD  — full access (edits, kill switch, commands)
  guest  + SG_GUEST_PASSWORD  — read-only; mutating methods return 403
Legacy DASH_USER / DASH_PASSWORD are not accepted. Without SG_ADMIN_PASSWORD the
server binds to 127.0.0.1 only. Controls (kill switch, resume) write to the journal /
kill file; the engine picks them up on its next loop — the dashboard never places orders itself.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import glob
import hashlib
import hmac
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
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


GRID_DB = ROOT / "state/grid_paper.db"
INPROC: dict = {}   # grid-serve: engine runs as a thread of this process (Render), not under ops/supervise.sh
_LOGC: dict = {}


def _restarts(log_path: Path) -> int:
    """Supervisor restart count from its log, re-read only when the log grows (cheap on refresh)."""
    try:
        st = log_path.stat()
    except OSError:
        return 0
    c = _LOGC.get(str(log_path))
    if c and c[0] == st.st_size:
        return c[1]
    pos, n = (c[2], c[1]) if c and st.st_size > c[2] else (0, 0)
    with open(log_path, "rb") as f:
        f.seek(pos)
        n += f.read().count(b"[supervisor] exit")
    _LOGC[str(log_path)] = (st.st_size, n, st.st_size)
    return n


def proc_health() -> dict:
    if INPROC.get("engine") is not None:
        du = shutil.disk_usage(ROOT)
        up = INPROC["engine"].is_alive()
        return {"inproc": True, "host": INPROC.get("host"),
                "procs": {"sg-gridpaper": {"supervisor_pid": "host", "child_pid": os.getpid(), "supervisor_up": up,
                                           "child_up": up, "restarts": 0}},
                "recorder": {}, "disk_free_gb": du.free / 1e9, "disk_total_gb": du.total / 1e9}
    out = {}
    for name in ("sg-gridpaper", "sg-recorder"):
        def pid(f):
            try:
                return int((ROOT / f"state/run/{f}").read_text().strip())
            except (OSError, ValueError):
                return None
        sp, cp = pid(f"{name}.supervisor.pid"), pid(f"{name}.pid")
        def alive(x):
            if not x:
                return False
            try:
                os.kill(x, 0); return True
            except OSError:
                return False
        out[name] = {"supervisor_pid": sp, "child_pid": cp, "supervisor_up": alive(sp), "child_up": alive(cp),
                     "restarts": _restarts(ROOT / f"logs/{name}.log")}
    rec = _jload(ROOT / "state/recorder_status.json", {}) or {}
    if rec.get("asof"):
        try:
            rec["status_age_s"] = (datetime.now(timezone.utc) - datetime.fromisoformat(rec["asof"])).total_seconds()
        except ValueError:
            pass
    du = shutil.disk_usage(ROOT)
    return {"procs": out, "recorder": rec, "disk_free_gb": du.free / 1e9, "disk_total_gb": du.total / 1e9}


_FAC: dict = {}


def feed_status() -> dict:
    """Price-feed source + age for the pages. In-process REST hub (grid-serve on Render) or, on the box, the
    grid engine's own websocket (age then = time since its last bar snapshot)."""
    hub = INPROC.get("feed")
    if hub is None:
        return {"kind": "ws", "source": "Hyperliquid websocket (grid engine on this host)", "mids_age_s": None}
    from ..grid_live import BOND_COIN, CLOCK_COIN, PAIRS
    if not _FAC:
        try:
            _FAC.update(json.load(open(Path(__file__).resolve().parents[2] / "data/ticks/factors.json"))["factors"])
        except Exception:  # noqa: BLE001
            pass
    st = hub.status([CLOCK_COIN, BOND_COIN] + list(PAIRS.values()))
    names = {CLOCK_COIN: "QQQ", BOND_COIN: "TLT", **{c: t for t, c in PAIRS.items()}}
    st["px"] = {names[c]: (v * _FAC.get(names[c], 1.0) if v is not None else None) for c, v in (st.get("px") or {}).items()}
    return st


def healthz_payload() -> dict:
    """Unauthenticated liveness for Render and keep-alive pings.

    Always reports ok=True and is served with HTTP 200 while this process can
    answer HTTP (so deploys and cold starts are not killed mid-warmup). Engine
    thread and feed ages are included when grid-serve is running in-process.
    """
    out = {"ok": True}
    try:
        ph = proc_health()
        if ph.get("inproc"):
            procs = (ph.get("procs") or {}).get("sg-gridpaper") or {}
            out["grid"] = bool(procs.get("child_up"))
            st = INPROC.get("statarb")
            out["statarb"] = bool(st.is_alive()) if st is not None else None
            if ph.get("host"):
                out["host"] = ph["host"]
        fs = feed_status()
        age = fs.get("mids_age_s")
        if age is not None:
            out["feed_age_s"] = age
    except Exception:  # noqa: BLE001
        pass
    return out


_GRID_BETAS: dict = {}
_GRID_SNAP: dict = {}
GRID_HEAVY = ("config", "trades", "equity", "qqq", "betas")


def grid_live_view(have: dict | None = None) -> dict:
    """grid_live_snapshot memoized for 1.5 s (all pollers share one build) with block versions: heavy blocks whose
    version matches `have` are left out (the page keeps its copy)."""
    import hashlib
    t = time.time()
    if _GRID_SNAP.get("db") != str(GRID_DB) or t - _GRID_SNAP.get("t", 0) > 1.5:
        full = grid_live_snapshot()
        v = {}
        for k in GRID_HEAVY:
            if k in full:
                v[k] = hashlib.sha1(json.dumps(_clean(full[k]), default=str, sort_keys=True).encode()).hexdigest()[:12]
        full["v"] = v
        _GRID_SNAP.update(db=str(GRID_DB), t=t, data=full)
    full = _GRID_SNAP["data"]
    if not have:
        return full
    return {k: x for k, x in full.items() if k not in GRID_HEAVY or have.get(k) != full["v"].get(k)}


def grid_live_snapshot(db: Path | None = None, bars_n: int = 3000) -> dict:
    """Read-only view of the running grid-live engine (journal written by the engine; never written here)."""
    from .. import grid_config
    out = {"health": proc_health(), "config": None, "live": {}, "trades": [], "equity": [], "qqq": [], "feed": feed_status()}
    try:
        out["config"] = grid_config.load() if grid_config.PATH.exists() else grid_config.fresh()
    except Exception as e:  # noqa: BLE001
        out["config_error"] = repr(e)
    db = db or GRID_DB
    if not Path(db).exists():
        return out
    c = _ro(str(db))
    kv = {r["k"]: json.loads(r["v"]) for r in _rows(c, "SELECT k, v FROM kv")}
    out["live"], out["meta"], out["applied"] = kv.get("grid_live", {}), kv.get("meta", {}), kv.get("grid_config_applied")
    out["trades"] = [json.loads(r["data"]) for r in _rows(c, "SELECT data FROM trades ORDER BY id DESC LIMIT 300")]
    eq: dict = {}
    for r in _rows(c, "SELECT ts, book, equity FROM equity ORDER BY ts"):
        d = eq.setdefault(r["ts"], {"ts": r["ts"], "total": 0.0})
        d["total"] += r["equity"]
        ps = r["book"].split("|")[1]
        d[ps] = d.get(ps, 0.0) + r["equity"]
    out["equity"] = _thin(list(eq.values()), 1500)
    bars = list(reversed(_rows(c, "SELECT ts, data FROM bars ORDER BY ts DESC LIMIT ?", (bars_n,))))
    c.close()
    out["qqq"] = _thin([[b["ts"], json.loads(b["data"]).get("QQQ")] for b in bars], 1500)
    L = out["live"]
    if L.get("asof"):
        out["live_age_s"] = (datetime.now(timezone.utc) - datetime.fromisoformat(L["asof"])).total_seconds()
        books = L.get("books", [])
        q = L.get("qqq")
        for b in books:                        # per open pair: spread now, distance to target / stop
            p = b.get("px")
            for sl in b.get("slots", []):
                if not (p and q):
                    sp = None
                elif "st" in sl and "sq" in sl:            # per-leg quantities (revert books)
                    sp = sl["st"] * (p - sl["pe"]) + sl["sq"] * (q - sl["qe"])
                else:
                    sp = sl["side"] * ((p - sl["pe"]) - (q - sl["qe"]))
                sl["spread"] = sp
                tg, st = sl.get("tg", b.get("target")), sl.get("sl", b.get("stop"))
                sl["to_target"] = None if (sp is None or tg is None) else tg - sp     # revert mode: target is a level
                sl["to_stop"] = None if (sp is None or not st) else sp + st
        out["totals"] = {"equity": sum(b["equity"] for b in books), "realized": sum(b["realized"] for b in books),
                         "unrealized": sum(b.get("unrealized", 0.0) for b in books),
                         "open": sum(b["open_pairs"] for b in books), "closed": sum(b["closed"] for b in books)}
        # beta leaderboard from the engine's own 100-trade bars once there are enough of them
        bkey = (str(db), len(bars), bars[-1]["ts"] if bars else None)
        if len(bars) >= 60 and _GRID_BETAS.get("key") == bkey:      # the board only changes when a bar closes
            out["betas"] = _GRID_BETAS["data"]
        elif len(bars) >= 60:
            try:
                from ..beta_board import board_from_bars
                df = pd.DataFrame([json.loads(b["data"]) for b in bars], index=pd.to_datetime([b["ts"] for b in bars]))
                names = [t for t in grid_config.TICKERS if t in df.columns]
                out["betas"] = dict(board_from_bars(df, names, min(48, len(df) // 2), top=20),
                                    source=f"grid-live 100-trade bars ({len(df)})")
                _GRID_BETAS.update(key=bkey, data=out["betas"])
            except Exception as e:  # noqa: BLE001
                out["betas_error"] = repr(e)
    if "betas" not in out:
        b = beta_board(next((d for d in Handler.dbs if "tick" in os.path.basename(d)), None), top=20)
        b["rows"] = [r for r in b.get("rows", []) if r["ticker"] in grid_config.TICKERS] or b.get("rows", [])
        out["betas"] = b
    return out


ADMIN_USER = "admin"
GUEST_USER = "guest"
PBKDF2_ITERS = 600_000
PBKDF2_ITERS_MIN = 100_000
AUTH_HASH_PATH = Path(__file__).resolve().parents[2] / "config" / "dash_auth.json"

_verify_cache: dict[bytes, bool] = {}
_cache_lock = threading.Lock()
_cache_secret = os.urandom(32)


def hash_password(password: str, iterations: int = PBKDF2_ITERS) -> str:
    """Salted PBKDF2-SHA256 hash, stored as pbkdf2_sha256$iters$salt_b64$dk_b64."""
    if iterations < PBKDF2_ITERS_MIN:
        raise ValueError("iterations too low")
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256$%d$%s$%s" % (
        iterations,
        base64.urlsafe_b64encode(salt).decode(),
        base64.urlsafe_b64encode(dk).decode(),
    )


def verify_password_hash(password: str, encoded: str) -> bool:
    try:
        algo, iters_s, salt_b64, dk_b64 = encoded.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iters_s)
        if iterations < PBKDF2_ITERS_MIN or iterations > 5_000_000:
            return False
        salt = base64.urlsafe_b64decode(salt_b64.encode())
        expected = base64.urlsafe_b64decode(dk_b64.encode())
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(got, expected)
    except (TypeError, ValueError, AttributeError):
        return False


def _cache_token(role: str, password: str) -> bytes:
    return hmac.new(_cache_secret, f"{role}\0{password}".encode("utf-8"), hashlib.sha256).digest()


def _verify_hash_cached(role: str, password: str, encoded: str) -> bool:
    if not encoded:
        return False
    token = _cache_token(role, password)
    with _cache_lock:
        hit = _verify_cache.get(token)
    if hit is not None:
        return hit
    ok = verify_password_hash(password, encoded)
    with _cache_lock:
        if len(_verify_cache) > 1024:
            _verify_cache.clear()
        _verify_cache[token] = ok
    return ok


def _load_hash_file() -> tuple[str, str]:
    path = AUTH_HASH_PATH
    if not path.is_file():
        return "", ""
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        log.warning("dash auth hash file unreadable: %s", e)
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    return str(data.get("admin_pw_hash") or ""), str(data.get("guest_pw_hash") or "")


def configure_auth(admin_password: str | None = None, guest_password: str | None = None,
                   admin_hash: str | None = None, guest_hash: str | None = None,
                   from_env: bool | None = None) -> None:
    """Load or override dashboard secrets. None + from_env (default when all None) reads SG_* and the hash file.

    DASH_USER / DASH_PASSWORD are intentionally ignored so retired credentials cannot log in.
    Plaintext SG_ADMIN_PASSWORD / SG_GUEST_PASSWORD stay valid (box). Hashes come from
    SG_ADMIN_PW_HASH / SG_GUEST_PW_HASH or config/dash_auth.json.
    """
    if from_env is None:
        from_env = admin_password is None and guest_password is None and admin_hash is None and guest_hash is None
    if from_env:
        if admin_password is None:
            admin_password = os.environ.get("SG_ADMIN_PASSWORD") or ""
        if guest_password is None:
            guest_password = os.environ.get("SG_GUEST_PASSWORD") or ""
        if admin_hash is None:
            admin_hash = os.environ.get("SG_ADMIN_PW_HASH") or ""
        if guest_hash is None:
            guest_hash = os.environ.get("SG_GUEST_PW_HASH") or ""
        file_admin, file_guest = _load_hash_file()
        admin_hash = admin_hash or file_admin
        guest_hash = guest_hash or file_guest
    Handler.admin_password = admin_password or ""
    Handler.guest_password = guest_password or ""
    Handler.admin_pw_hash = admin_hash or ""
    Handler.guest_pw_hash = guest_hash or ""
    with _cache_lock:
        _verify_cache.clear()


def auth_configured() -> bool:
    return bool(Handler.admin_password or Handler.guest_password
                or Handler.admin_pw_hash or Handler.guest_pw_hash)


def _digest_eq(a: str, b: str) -> bool:
    try:
        return hmac.compare_digest(a, b)
    except (TypeError, ValueError):
        return False


def _role_for(user: str, password: str) -> str | None:
    """Check admin then guest via plaintext and/or salted hash. Dummy compares fill missing slots."""
    admin_pw, guest_pw = Handler.admin_password, Handler.guest_password
    admin_h, guest_h = Handler.admin_pw_hash, Handler.guest_pw_hash
    ok_admin_pw = _digest_eq(user, ADMIN_USER) and _digest_eq(password, admin_pw or "\x00") and bool(admin_pw)
    ok_guest_pw = _digest_eq(user, GUEST_USER) and _digest_eq(password, guest_pw or "\x00") and bool(guest_pw)
    ok_admin_h = _digest_eq(user, ADMIN_USER) and bool(admin_h) and _verify_hash_cached("admin", password, admin_h)
    ok_guest_h = _digest_eq(user, GUEST_USER) and bool(guest_h) and _verify_hash_cached("guest", password, guest_h)
    if ok_admin_pw or ok_admin_h:
        return "admin"
    if ok_guest_pw or ok_guest_h:
        return "guest"
    return None


def _auth_label() -> str:
    parts = []
    if Handler.admin_password or Handler.admin_pw_hash:
        parts.append("admin" + ("(hash)" if Handler.admin_pw_hash and not Handler.admin_password else ""))
    if Handler.guest_password or Handler.guest_pw_hash:
        parts.append("guest" + ("(hash)" if Handler.guest_pw_hash and not Handler.guest_password else ""))
    if getattr(Handler, "require_auth", False) and not parts:
        return "fail-closed"
    return "+".join(parts) if parts else "off"


class Handler(BaseHTTPRequestHandler):
    dbs: list[str] = []
    results_dir = "results"
    admin_password = ""
    guest_password = ""
    admin_pw_hash = ""
    guest_pw_hash = ""
    require_auth = False  # True when a public bind has no secrets: start anyway, every request is 401

    def log_message(self, fmt, *a):
        log.debug(fmt, *a)

    def _auth_required(self) -> bool:
        return auth_configured() or bool(getattr(self, "require_auth", False))

    def _auth(self) -> bool:
        if not self._auth_required():
            self.auth_user, self.auth_role = "local", "admin"
            return True
        role = None
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                u, _, p = base64.b64decode(h[6:]).decode().partition(":")
                role = _role_for(u, p)
            except Exception:
                role = None
        if role:
            self.auth_user = ADMIN_USER if role == "admin" else GUEST_USER
            self.auth_role = role
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="SpreadGrid"')
        self.end_headers()
        return False

    def _require_admin(self) -> bool:
        if getattr(self, "auth_role", None) == "guest":
            self._send(403, {"error": "guest login is read-only"})
            return False
        return True

    def _inject_role_ui(self, html: bytes) -> bytes:
        """Hide edit/kill controls for guest and show a view-only banner. CSS/JS only; pages stay unchanged."""
        role = getattr(self, "auth_role", "") or "admin"
        snippet = (
            f"<script>window.SG_ROLE={json.dumps(role)};</script>"
            "<style>"
            "html.sg-guest [data-admin-only],html.sg-guest .card:has(#ed),"
            "html.sg-guest .card:has(#ed-note),html.sg-guest #ra-all,"
            "html.sg-guest #b_kill,html.sg-guest #b_flat,html.sg-guest #kill,"
            "html.sg-guest button.kill{display:none!important}"
            ".sg-guest-banner{position:sticky;top:0;z-index:40;background:#eff6ff;color:#1e3a8a;"
            "font:600 12px/1.4 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;"
            "padding:6px 16px;border-bottom:1px solid #bfdbfe;text-align:center}"
            "</style>"
            "<script>(function(){var r=window.SG_ROLE;if(r!=='guest')return;"
            "document.documentElement.classList.add('sg-guest');"
            "document.addEventListener('DOMContentLoaded',function(){"
            "document.body.classList.add('role-guest');"
            "var b=document.createElement('div');b.className='sg-guest-banner';"
            "b.textContent='Guest · view only';document.body.prepend(b);"
            "document.addEventListener('click',function(e){"
            "var t=e.target&&e.target.closest&&e.target.closest('#b_kill,#b_flat,#kill,#ra-all,[data-admin-only],button.kill');"
            "if(t){e.preventDefault();e.stopPropagation();}},true);"
            "});})();</script>"
        ).encode()
        lower = html.lower()
        idx = lower.find(b"<head>")
        if idx >= 0:
            insert = idx + len(b"<head>")
            return html[:insert] + snippet + html[insert:]
        return snippet + html

    def _send(self, code, body, ctype="application/json"):
        if "text/html" in ctype and isinstance(body, (bytes, bytearray)):
            body = self._inject_role_ui(bytes(body))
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
        role = getattr(self, "auth_role", None)
        if role:
            self.send_header("X-SG-Role", role)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _db(self, q) -> str | None:
        name = (q.get("db") or [""])[0]
        for d in self.dbs:
            if os.path.basename(d) == name or not name:
                return d
        return None

    def do_HEAD(self):
        # Uptime monitors often probe with HEAD. Only /healthz is unauthenticated.
        if self.path.split("?", 1)[0] == "/healthz":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.end_headers()

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/healthz":
            return self._send(200, healthz_payload())
        if not self._auth():
            return
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/api/me":
            role = getattr(self, "auth_role", "admin")
            user = getattr(self, "auth_user", "local")
            return self._send(200, {"user": user, "role": role, "readonly": role == "guest"})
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
        if u.path in ("/statarb", "/statarb.html"):
            return self._send(200, (HERE / "statarb.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/statarb":
            from . import statarb_api
            try:
                try:
                    have = json.loads((q.get("v") or ["{}"])[0]) or None
                except ValueError:
                    have = None
                return self._send(200, statarb_api.snapshot((q.get("pair") or [None])[0], (q.get("h") or [None])[0],
                                                            have if isinstance(have, dict) else None))
            except sqlite3.Error as e:
                return self._send(503, {"error": f"journal busy: {e}"})
        if u.path == "/statarb_compare.js":
            return self._send(200, (HERE / "statarb_compare.js").read_bytes(), "application/javascript; charset=utf-8")
        if u.path == "/api/statarb-compare":
            from . import statarb_api
            return self._send(200, statarb_api.compare((q.get("v") or [None])[0]))
        if u.path == "/api/statarb-backtest":
            from . import statarb_api
            return self._send(200, statarb_api.backtest())
        if u.path in ("/grid", "/grid.html"):
            return self._send(200, (HERE / "grid_live.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/grid-live":
            try:
                try:
                    have = json.loads((q.get("v") or ["{}"])[0]) or None
                except ValueError:
                    have = None
                return self._send(200, grid_live_view(have if isinstance(have, dict) else None))
            except sqlite3.Error as e:
                return self._send(503, {"error": f"journal busy: {e}"})
        if u.path == "/api/grid-config":
            from .. import grid_config
            return self._send(200, grid_config.load() if grid_config.PATH.exists() else grid_config.fresh())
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
            return self._send(200, healthz_payload())
        self._send(404, {"error": "not found"})

    def _edit_ok(self) -> str | None:
        """Edits need: (a) a dashboard password set and Basic auth passed as admin (checked by
        _auth / _require_admin), or no password and a loopback client; (b) a JSON body with the
        X-SG-Edit header and a same-host Origin (blocks cross-site form posts / CSRF)."""
        if not self._auth_required() and self.client_address[0] not in ("127.0.0.1", "::1"):
            return "edits are local-only unless a dashboard password is set"
        if self.headers.get("X-SG-Edit") != "1" or "application/json" not in (self.headers.get("Content-Type") or ""):
            return "missing X-SG-Edit header or JSON body"
        o = self.headers.get("Origin")
        if o and urlparse(o).netloc != self.headers.get("Host"):
            return "cross-origin edit refused"
        return None

    def _grid_post(self, path):
        from .. import grid_config
        why = self._edit_ok()
        if why:
            return self._send(403, {"error": why})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 10000:
                return self._send(413, {"error": "body too large"})
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._send(400, {"error": "invalid JSON"})
        cfg = grid_config.load()
        ticker, pset = str(body.pop("ticker", "")), str(body.pop("pset", ""))
        by = "dashboard" + (f" ({getattr(self, 'auth_user', 'admin')})" if self._auth_required() else " (local)")
        if path == "/api/grid-config":
            cfg, errs = grid_config.apply_update(cfg, ticker, pset, body, by=by)
        else:
            cfg, errs = grid_config.request_reanchor(cfg, ticker, pset or "*", by=by)
        if errs:
            return self._send(400, {"error": "; ".join(errs), "errors": errs})
        grid_config.save(cfg)
        log.info("grid config v%s saved: %s %s", cfg["version"], path, cfg["changelog"][-1])
        return self._send(200, {"ok": True, "version": cfg["version"], "change": cfg["changelog"][-1],
                                "pair": cfg["pairs"].get(ticker, {}).get(pset) if ticker != "*" else None})

    def do_PUT(self):
        self._deny_mutate()

    def do_DELETE(self):
        self._deny_mutate()

    def do_PATCH(self):
        self._deny_mutate()

    def _deny_mutate(self):
        if not self._auth():
            return
        if not self._require_admin():
            return
        self._send(405, {"error": "method not allowed"})

    def do_POST(self):
        if not self._auth():
            return
        if not self._require_admin():
            return
        u = urlparse(self.path)
        if u.path in ("/api/grid-config", "/api/grid-reanchor"):
            return self._grid_post(u.path)
        if u.path == "/api/statarb-cmd":
            from . import statarb_api
            why = self._edit_ok()
            if why:
                return self._send(403, {"error": why})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 2000)) or b"{}")
                return self._send(200, {"ok": True, "cmd": statarb_api.command(body, "dashboard" + (f" ({getattr(self, 'auth_user', 'admin')})" if self._auth_required() else " (local)"))})
            except (ValueError, sqlite3.Error) as e:
                return self._send(400, {"error": str(e)})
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


def serve(dbs: list[str], port: int = 8080, results_dir: str = "results", host: str | None = None,
          admin_password: str | None = None, guest_password: str | None = None,
          admin_hash: str | None = None, guest_hash: str | None = None):
    if admin_password is None and guest_password is None and admin_hash is None and guest_hash is None:
        configure_auth()
    else:
        configure_auth(admin_password or "", guest_password or "", admin_hash or "", guest_hash or "", from_env=False)
    Handler.dbs = dbs
    Handler.results_dir = results_dir
    public = host not in (None, "127.0.0.1", "::1")
    if host is None:
        host = "0.0.0.0" if auth_configured() else "127.0.0.1"
        public = host != "127.0.0.1"
    # Public bind with no secrets must still start: every request (except /healthz) returns 401.
    Handler.require_auth = auth_configured() or public
    if public and not auth_configured():
        log.warning("dashboard on %s has no admin/guest secrets; failing closed (401)", host)
    srv = ThreadingHTTPServer((host, port), Handler)
    log.info("dashboard on http://%s:%d  books=%s  auth=%s", host, port, dbs, _auth_label())
    return srv
