"""Read-only API for the /statarb page (stat-arb v2 PAPER engine journal). The only write is the operator
command row kv 'sa_cmd' (kill switch on/off, flatten) that the engine picks up on its next poll."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB = Path(os.environ.get("SG_STATARB_DB") or ROOT / "state/statarb_paper.db")
_HIST: dict = {"mtime": None, "asof": None, "data": None}
_BT: dict = {"mtime": None, "data": None}


def _ro():
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5, check_same_thread=False)
    return c


def _kv(c, k):
    r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else None


def backtest() -> dict:
    files = [ROOT / "results" / f for f in ("statarb_v2.json", "statarb_v2_final.json", "statarb_v2_risk.json",
                                            "statarb_scan_bt.json", "statarb_ml.json")]
    m = tuple(f.stat().st_mtime if f.exists() else 0 for f in files)
    if _BT["mtime"] == m:
        return _BT["data"]
    load = lambda f: json.load(open(f)) if f.exists() else {}  # noqa: E731
    v2, fin, risk, scan, ml = (load(f) for f in files)
    keys = ("trades", "net", "max_dd", "sharpe", "sharpe_ci", "psr", "dsr", "win_pct", "pf", "avg_hold_h", "calmar", "oos_days")
    pick = lambda d: {k: d.get(k) for k in keys} if d else {}  # noqa: E731
    out = dict(generated=v2.get("generated"), folds=v2.get("folds"), n_variants=v2.get("n_variants"),
               n_families=v2.get("n_families"), start_rule=v2.get("start_rule"),
               start=pick(v2.get("start")), nested=pick(v2.get("nested")), nested_picks=v2.get("nested_picks"),
               best_family=v2.get("best_family_full_oos"), families=(v2.get("families") or [])[:12],
               single_shot=[{k: s.get(k) for k in ("universe", "sizing", "pick", "net", "max_dd", "sharpe", "trades")}
                            for s in v2.get("single_shot", [])],
               final=dict(rule=fin.get("rule"), risk=fin.get("risk"), stats=fin.get("stats"), per_pair=fin.get("per_pair"),
                          equity=fin.get("equity")),
               risk_grid=risk.get("grid"), cost=risk.get("cost"), folds_final=risk.get("folds"), lopo=risk.get("lopo"),
               equity=v2.get("equity"),
               scan=dict(rules=scan.get("rules"), every_bars=scan.get("every_bars"), symbols=scan.get("symbols"),
                         variants={k: {kk: vv for kk, vv in v.items() if not isinstance(vv, list)}
                                   for k, v in (scan.get("variants") or {}).items()}),
               ml={k: ml.get(k) for k in ("samples", "oos_samples", "embargo_bars", "features", "base_rate", "results",
                                          "best", "mode", "verdict", "importances", "version")})
    _BT.update(mtime=m, data=out)
    return out


def snapshot(pair: str | None, hist_asof: str | None) -> dict:
    if not DB.exists():
        return {"error": "stat-arb engine journal not found (engine not started yet)"}
    c = _ro()
    try:
        live = _kv(c, "sa_live") or {}
        out = {"live": live, "server_time": time.time()}
        # history: parse once per engine publish
        r = c.execute("SELECT v FROM kv WHERE k='sa_hist'").fetchone()
        if r:
            h = r[0]
            if _HIST["mtime"] != hash(h[:200]):
                d = json.loads(h)
                _HIST.update(mtime=hash(h[:200]), asof=d.get("asof"), data=d)
            d = _HIST["data"]
            out["hist_asof"] = d.get("asof")
            if pair and pair in d.get("pairs", {}) and hist_asof != f'{d.get("asof")}|{pair}':
                out["hist"] = {"t": d["t"], **d["pairs"][pair]}
                out["hist_key"] = f'{d.get("asof")}|{pair}'
        eq = c.execute("SELECT ts, equity FROM equity WHERE book='total' ORDER BY ts").fetchall()
        if len(eq) > 1500:
            st = len(eq) / 1500
            eq = [eq[int(i * st)] for i in range(1500)] + [eq[-1]]
        out["equity"] = eq
        if pair:
            pe = c.execute("SELECT ts, equity FROM equity WHERE book=? ORDER BY ts", (pair,)).fetchall()
            out["pair_equity"] = pe[-1500:]
        ev = c.execute("SELECT id, ts, data FROM trades ORDER BY id DESC LIMIT 250").fetchall()
        out["events"] = [{"ts": t, **json.loads(d), "eid": i} for i, t, d in ev]
        if pair:
            mk = c.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"open\"%' OR data LIKE '{\"type\": \"close\"%' "
                           "ORDER BY id DESC LIMIT 400").fetchall()
            out["markers"] = [m for m in (json.loads(x[0]) for x in mk) if m.get("pair") == pair]
        out["scan"] = _kv(c, "sa_scan")
        from .server import feed_status
        f = feed_status()
        out["feed_hub"] = {k: f.get(k) for k in ("kind", "source", "mids_age_s", "clock_age_s", "errors",
                                                 "rate_limited", "weight_per_min", "weight_limit", "websockets")}
        cmd = _kv(c, "sa_cmd")
        out["cmd"] = cmd
        out["variants"] = variants(c, live, pair)
    finally:
        c.close()
    return out


def _thin(eq, n=1500):
    if len(eq) > n:
        st = len(eq) / n
        eq = [eq[int(i * st)] for i in range(n)] + [eq[-1]]
    return eq


def variants(c, live: dict, pair: str | None) -> list[dict]:
    """Live paper book + PAPER shadow books (config/statarb_shadow.json), side by side."""
    import threading
    from ..statarb_shadow_cfg import load_cfg, stats_from_journal
    tot = (live or {}).get("totals") or {}
    lst = stats_from_journal(c, threading.Lock(), float(tot.get("equity") or 0.0))
    out = [dict(id="live", label="Live (unchanged rule)", stats=lst,
                open=sum(1 for p in (live or {}).get("pairs", []) if p.get("side")), equity=None, markers=None)]
    for cfg in load_cfg():
        path = DB.with_name(f"statarb_shadow_{cfg['id']}.db")
        row = dict(id=cfg["id"], label=cfg.get("label", cfg["id"]), cfg=cfg, stats=None, open=None, equity=[], markers=[])
        if not path.exists():
            row["error"] = "shadow journal not created yet (engine restart pending)"
            out.append(row)
            continue
        try:
            sc = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5, check_same_thread=False)
            try:
                sh = _kv(sc, "sh_live") or {}
                row.update(stats=sh.get("stats"), open=sh.get("open"), positions=sh.get("positions"), risk=sh.get("risk"),
                           ml=sh.get("ml"), asof=sh.get("asof"), started=sh.get("started"), recent=(sh.get("recent") or [])[-15:])
                row["equity"] = _thin(sc.execute("SELECT ts, equity FROM equity WHERE book='total' ORDER BY ts").fetchall())
                if pair:
                    mk = sc.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"open\"%' OR data LIKE "
                                    "'{\"type\": \"close\"%' ORDER BY id DESC LIMIT 400").fetchall()
                    row["markers"] = [m for m in (json.loads(x[0]) for x in mk) if m.get("pair") == pair]
            finally:
                sc.close()
        except Exception as e:  # noqa: BLE001
            row["error"] = f"shadow journal unreadable ({type(e).__name__})"
        out.append(row)
    return out


def command(body: dict, by: str) -> dict:
    """Operator commands: {"kill": true|false} or {"flatten": true}. Written to kv; the engine acts."""
    cmd = {}
    if "kill" in body:
        cmd["kill"] = bool(body["kill"])
    if body.get("flatten"):
        cmd["flatten"] = True
    if not cmd:
        raise ValueError("expected kill or flatten")
    cmd.update(seq=time.time(), by=by, ts=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    c = sqlite3.connect(DB, timeout=10)
    try:
        c.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
        c.execute("INSERT OR REPLACE INTO kv VALUES('sa_cmd', ?)", (json.dumps(cmd),))
        c.commit()
    finally:
        c.close()
    return cmd
