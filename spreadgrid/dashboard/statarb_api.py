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


SECTOR = {
    "Semis": "NVDA AMD MU INTC AVGO QCOM ARM MRVL AMAT LRCX TER SMCI SNDK WDC STX LITE COHR CRDO AAOI CIEN GLW TSM ASML UMC SMH",
    "Mega-cap tech": "AAPL MSFT GOOGL AMZN META NFLX ORCL IBM MAGS",
    "Software": "PLTR CRWD NET PANW NOW ZM DELL TTWO RDDT EBAY IGV DKNG",
    "AI infra / power": "CRWV NBIS IREN CIFR BE VST GEV",
    "Crypto-linked": "MSTR COIN CRCL HOOD BMNR",
    "Consumer / other": "TSLA RIVN COST GME BB RKLB USAR SOFI BX ICE CVX LLY HIMS MRNA TWST GPRO IONQ",
    "ETFs (sector / country)": "XBI XLE GDX URNM EWY EWT EWJ EWZ",
    "Index": "QQQ",
}
SECTOR_OF = {t: k for k, v in SECTOR.items() for t in v.split()}
CAPITAL = 12000.0          # NAV base = the book's max gross limit (paper; P&L is booked on top of it)
_CACHE: dict = {}


def _ver(*a) -> str:
    return "|".join(str(x) for x in a)


def _daily(eq_rows) -> list[tuple[str, float]]:
    """[(ts, equity)] -> [(NY day, P&L that day)] from the last equity print of each day."""
    from zoneinfo import ZoneInfo
    from datetime import datetime
    ny = ZoneInfo("America/New_York")
    last: dict[str, float] = {}
    for ts, v in eq_rows:
        try:
            d = datetime.fromisoformat(str(ts).replace(" ", "T")).astimezone(ny).date().isoformat()
        except ValueError:
            continue
        last[d] = float(v)
    days = sorted(last)
    out, prev = [], 0.0
    for d in days:
        out.append((d, last[d] - prev))
        prev = last[d]
    return out


def risk_metrics(daily: list[tuple[str, float]], source: str) -> dict:
    import math
    x = [v for _, v in daily]
    n = len(x)
    if n < 2:
        return dict(source=source, days=n)
    xs = sorted(x)
    k = max(1, int(math.floor(0.05 * n)))
    var95 = -xs[k - 1] if n >= 20 else -xs[0]
    es95 = -sum(xs[:k]) / k
    mu = sum(x) / n
    sd = (sum((v - mu) ** 2 for v in x) / (n - 1)) ** 0.5
    cum = peak = dd = 0.0
    for v in x:
        cum += v
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    return dict(source=source, days=n, var95=var95, es95=es95, sharpe=(mu / sd * 252 ** 0.5) if sd > 0 else None,
                max_dd=dd, mean=mu, sd=sd)


def _bt_daily() -> list[tuple[str, float]]:
    e = (backtest().get("final") or {}).get("equity") or {}
    ts, pnl = e.get("ts") or [], e.get("pnl") or []
    out, prev = [], 0.0
    for t, v in zip(ts, pnl):
        out.append((str(t)[:10], float(v) - prev))
        prev = float(v)
    return out


def qqq_betas(hist: dict | None, win: int = 140) -> dict[str, float]:
    """Each ticker's beta of 60m log returns to QQQ over the last `win` bars (from the published pair history)."""
    import numpy as np
    if not hist:
        return {}
    key = ("qb", hist.get("asof"))
    if _CACHE.get("qb_key") == key:
        return _CACHE["qb"]
    series: dict[str, list] = {}
    for k, h in (hist.get("pairs") or {}).items():
        a, b = k.split("/")
        series.setdefault(a, h.get("A"))
        series.setdefault(b, h.get("B"))
    q = series.get("QQQ")
    out = {"QQQ": 1.0}
    if q:
        rq = np.diff(np.log(np.asarray(q[-win - 1:], float)))
        for t, v in series.items():
            if t == "QQQ" or not v:
                continue
            r = np.diff(np.log(np.asarray(v[-win - 1:], float)))
            m = np.isfinite(r) & np.isfinite(rq[-len(r):]) if len(r) <= len(rq) else None
            if m is None or m.sum() < 30:
                continue
            rr, qq = r[m], rq[-len(r):][m]
            vq = float(qq.var())
            if vq > 0:
                out[t] = float(((rr - rr.mean()) * (qq - qq.mean())).mean() / vq)
    _CACHE.update(qb_key=key, qb=out)
    return out


def exposure(positions: list[dict], pairs_px: dict[str, tuple], betas: dict[str, float]) -> dict:
    """positions: [{key, qa, qb, upnl}] -> per-ticker / per-sector notionals, gross, net, QQQ-beta-adjusted."""
    tick: dict[str, float] = {}
    for p in positions:
        a, b = p["key"].split("/")
        pa, pb = pairs_px.get(p["key"], (None, None))
        if pa:
            tick[a] = tick.get(a, 0.0) + float(p.get("qa") or 0) * pa
        if pb:
            tick[b] = tick.get(b, 0.0) + float(p.get("qb") or 0) * pb
    sect: dict[str, float] = {}
    for t, v in tick.items():
        sect[SECTOR_OF.get(t, "Other")] = sect.get(SECTOR_OF.get(t, "Other"), 0.0) + v
    badj = sum(v * betas.get(t, 1.0 if t == "QQQ" else float("nan")) for t, v in tick.items()
               if t in betas or t == "QQQ")
    return dict(by_ticker=sorted(([t, v, betas.get(t)] for t, v in tick.items()), key=lambda r: -abs(r[1])),
                by_sector=sorted(([k, v] for k, v in sect.items()), key=lambda r: -abs(r[1])),
                gross=sum(abs(v) for v in tick.values()), net=sum(tick.values()), beta_adj=badj,
                beta_missing=[t for t in tick if t not in betas])


def mid_slip_bps(px, mid, qty=None) -> float | None:
    """Adverse slippage vs mid, in bps. A buy (qty>0) above mid, or a sell below mid, is positive."""
    try:
        px, mid = float(px), float(mid)
    except (TypeError, ValueError):
        return None
    if mid == 0 or px != px or mid != mid:
        return None
    s = (px - mid) / mid * 1e4
    if qty is not None and float(qty) < 0:
        s = -s
    return s


def attribution(conn, upnl: dict[str, float], open_funding: dict[str, float] | None = None) -> dict:
    rows = conn.execute("SELECT ts, data FROM trades WHERE data LIKE '{\"type\": \"close\"%' ORDER BY id").fetchall()
    pair: dict[str, list] = {}
    for _ts, d in rows:
        e = json.loads(d)
        r = pair.setdefault(e.get("pair", "?"), [0.0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0])
        r[0] += float(e.get("pnl") or 0)
        r[1] += 1
        r[2] += 1 if float(e.get("pnl") or 0) > 0 else 0
        r[4] += float(e.get("fees") or 0)
        r[5] += float(e.get("funding") or 0)
        r[6] += float(e.get("leg_a") or 0)
        r[7] += float(e.get("leg_b") or 0)
    for k, v in upnl.items():
        pair.setdefault(k, [0.0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0])[3] = v
    by_pair = sorted(({"pair": k, "realized": v[0], "trades": v[1], "wins": v[2], "upnl": v[3],
                       "fees": v[4], "funding": v[5], "leg_a": v[6], "leg_b": v[7], "total": v[0] + v[3]}
                      for k, v in pair.items()), key=lambda r: r["total"])
    fund_open = sum((open_funding or {}).values())
    costs = dict(fees=sum(v[4] for v in pair.values()),
                 funding_closed=sum(v[5] for v in pair.values()),
                 funding_open=fund_open,
                 funding=sum(v[5] for v in pair.values()) + fund_open,
                 leg_a=sum(v[6] for v in pair.values()),
                 leg_b=sum(v[7] for v in pair.values()),
                 realized=sum(v[0] for v in pair.values()),
                 unrealized=sum(upnl.values()))
    return dict(by_pair=by_pair, costs=costs)


def snapshot(pair: str | None, hist_asof: str | None, have: dict | None = None) -> dict:
    """Full view (have=None) or only the blocks whose version differs from `have` (block -> version string).
    Unchanged heavy blocks (equity, events, scan, attribution, risk, variant equity) are left out: the page
    keeps its copy. out['v'] carries every block version."""
    if not DB.exists():
        return {"error": "stat-arb engine journal not found (engine not started yet)"}
    ck = (str(DB), pair, hist_asof)
    hit = _CACHE.get("snap")
    if have and hit and hit[0] == ck and time.time() - hit[1] < 1.5:     # pollers share one build
        full = hit[2]
    else:
        full = _snapshot_full(pair, hist_asof)
        _CACHE["snap"] = (ck, time.time(), full)
    if not have:
        return full
    out = {k: v for k, v in full.items() if k not in full.get("v", {}) or have.get(k) != full["v"][k]}
    out["v"] = full.get("v", {})
    return out


def _snapshot_full(pair: str | None, hist_asof: str | None) -> dict:
    c = _ro()
    v: dict[str, str] = {}
    try:
        live = _kv(c, "sa_live") or {}
        out = {"live": live, "server_time": time.time(), "v": v}
        d = None
        r = c.execute("SELECT v FROM kv WHERE k='sa_hist'").fetchone()
        if r:
            h = r[0]
            if _HIST["mtime"] != hash(h[:200]):
                dd = json.loads(h)
                _HIST.update(mtime=hash(h[:200]), asof=dd.get("asof"), data=dd)
            d = _HIST["data"]
            out["hist_asof"] = d.get("asof")
            if pair and pair in d.get("pairs", {}) and hist_asof != f'{d.get("asof")}|{pair}':
                out["hist"] = {"t": d["t"], **d["pairs"][pair]}
                out["hist_key"] = f'{d.get("asof")}|{pair}'
        # slim pair rows: the quote-level tail only for the selected pair; last 16 bar z for the heatmap
        hp = (d or {}).get("pairs", {})
        slim = []
        for p in live.get("pairs", []):
            q = {k: x for k, x in p.items() if k != "live" or p.get("key") == pair}
            zh = (hp.get(p.get("key")) or {}).get("z") or []
            q["zh"] = [round(z, 2) if isinstance(z, (int, float)) and z == z else None for z in zh[-16:]]
            slim.append(q)
        if live:
            out["live"] = {**live, "pairs": slim}
        eq = c.execute("SELECT ts, equity FROM equity WHERE book='total' ORDER BY ts").fetchall()
        v["equity"] = _ver(len(eq), eq[-1][0] if eq else "")
        out["equity"] = _thin(eq)
        if pair:
            pe = c.execute("SELECT ts, equity FROM equity WHERE book=? ORDER BY ts", (pair,)).fetchall()
            out["pair_equity"] = pe[-1500:]
        ev = c.execute("SELECT id, ts, data FROM trades ORDER BY id DESC LIMIT 250").fetchall()
        v["events"] = _ver(ev[0][0] if ev else 0)
        out["events"] = [{"ts": t, **json.loads(dd), "eid": i} for i, t, dd in ev]
        if pair:
            mk = c.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"open\"%' OR data LIKE '{\"type\": \"close\"%' "
                           "ORDER BY id DESC LIMIT 400").fetchall()
            out["markers"] = [m for m in (json.loads(x[0]) for x in mk) if m.get("pair") == pair]
        out["scan"] = _kv(c, "sa_scan")
        v["scan"] = _ver((out["scan"] or {}).get("asof"))
        from .server import feed_status
        f = feed_status()
        out["feed_hub"] = {k: f.get(k) for k in ("kind", "source", "mids_age_s", "clock_age_s", "errors",
                                                 "rate_limited", "weight_per_min", "weight_limit", "websockets")}
        out["cmd"] = _kv(c, "sa_cmd")
        try:
            out["variants"] = variants(c, live, pair)
        except Exception as e:  # noqa: BLE001  (a shadow problem must never break the live view)
            out["variants"] = [dict(id="live", label="Live", stats=None, error=f"variants unavailable ({type(e).__name__})")]
        # institutional header / risk blocks, per book (live, A, B)
        try:
            out["books"] = _books(c, live, d, eq, out["variants"])
            v["books"] = _ver(v["equity"], v["events"], *(x.get("asof") for x in out["variants"]),
                              round(time.time() / 15))      # unrealized moves: refresh at most every 15 s
        except Exception as e:  # noqa: BLE001
            out["books_error"] = f"{type(e).__name__}: {e}"
        veq = {x["id"]: x.pop("equity", None) for x in out["variants"] if isinstance(x.get("equity"), list)}
        out["veq"] = veq
        v["veq"] = _ver(*(f"{k}:{len(x)}:{x[-1][0] if x else ''}" for k, x in veq.items()))
    finally:
        c.close()
    return out


def _books(c, live: dict, hist: dict | None, eq_rows, vars_: list[dict]) -> dict:
    pairs = live.get("pairs", [])
    pxm = {p["key"]: (p.get("px_a"), p.get("px_b")) for p in pairs}
    betas = qqq_betas(hist)
    risk = live.get("risk") or {}
    bt = _bt_daily()
    out = {}
    lpos = [dict(key=p["key"], side=p.get("side"), qa=p.get("qa"), qb=p.get("qb"), upnl=p.get("upnl"), z=p.get("z"),
                 entry_z=p.get("entry_z"), entry_ts=p.get("entry_ts"), bars_held=p.get("bars_held"), tmax=p.get("tmax"),
                 funding=p.get("funding"), ml_p=p.get("ml_p")) for p in pairs if p.get("side")]
    tot = live.get("totals") or {}
    dl = _daily(eq_rows)
    out["live"] = dict(nav=CAPITAL + float(tot.get("equity") or 0), pnl=tot.get("equity"), day_pnl=tot.get("day_pnl"),
                       positions=lpos, exposure=exposure(lpos, pxm, betas), daily=dl[-60:],
                       risk_live=risk_metrics(dl, "live journal"), risk_bt=risk_metrics(bt, "backtest (final rule, OOS)"),
                       attribution=attribution(c, {p["key"]: float(p.get("upnl") or 0) for p in lpos},
                                               {p["key"]: float(p.get("funding") or 0) for p in lpos}),
                       costs=dict(fees=tot.get("fees"), funding=tot.get("funding"),
                                  realized=tot.get("realized"), unrealized=tot.get("unrealized")),
                       kill=risk.get("kill"), kill_reason=risk.get("kill_reason"))
    for x in vars_:
        if x.get("id") == "live":
            continue
        path = DB.with_name(f"statarb_shadow_{x['id']}.db")
        if not path.exists():
            continue
        sc = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5, check_same_thread=False)
        try:
            sh = _kv(sc, "sh_live") or {}
            pos = sh.get("positions") or []
            seq = sc.execute("SELECT ts, equity FROM equity WHERE book='total' ORDER BY ts").fetchall()
            ds = _daily(seq)
            attr = attribution(sc, {p["key"]: float(p.get("upnl") or 0) for p in pos},
                               {p["key"]: float(p.get("funding") or 0) for p in pos})
            tot_sh = sh.get("totals") or {}
            ac = attr.get("costs") or {}
            out[x["id"]] = dict(nav=CAPITAL + float(sh.get("equity") or 0), pnl=sh.get("equity"), day_pnl=sh.get("day_pnl"),
                                positions=pos, exposure=exposure(pos, pxm, betas), daily=ds[-60:],
                                risk_live=risk_metrics(ds, "shadow journal"), risk_bt=None,
                                attribution=attr,
                                costs=dict(fees=tot_sh.get("fees", ac.get("fees")),
                                           funding=tot_sh.get("funding", ac.get("funding")),
                                           realized=tot_sh.get("realized", ac.get("realized")),
                                           unrealized=tot_sh.get("unrealized", ac.get("unrealized"))),
                                kill=(sh.get("risk") or {}).get("kill"), kill_reason=(sh.get("risk") or {}).get("kill_reason"))
        finally:
            sc.close()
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
    le = ((live or {}).get("scanner") or {}).get("live_entries")
    live_label = "Live · core 17" if le == "core" else "Live (unchanged rule)"
    out = [dict(id="live", label=live_label, stats=lst,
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
                           ml=sh.get("ml"), earnings=sh.get("earnings"), asof=sh.get("asof"), started=sh.get("started"), recent=(sh.get("recent") or [])[-15:])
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


def compare(have: str | None = None) -> dict:
    """All books on one clock (Live's start): replay of the later-started books + their real journals. Read-only."""
    if not DB.exists():
        return {"error": "stat-arb engine journal not found (engine not started yet)"}
    try:
        from .. import statarb_compare as C
        from ..statarb_shadow_cfg import load_cfg
        return C.payload(DB, load_cfg(), have)
    except sqlite3.Error as e:
        return {"error": f"journal busy ({type(e).__name__}); retrying"}
    except Exception as e:  # noqa: BLE001  (the comparison panel must never break the page)
        return {"error": f"comparison unavailable ({type(e).__name__}: {e})"}


def command(body: dict, by: str) -> dict:
    """Operator commands: {"kill": true|false} or {"flatten": true}. Written to kv; the engine acts."""
    cmd = {}
    if "kill" in body:
        cmd["kill"] = bool(body["kill"])
    if body.get("flatten"):
        cmd["flatten"] = True
    if body.get("skip"):
        t = str(body["skip"]).upper().strip()
        if not t.replace(".", "").isalnum() or len(t) > 12:
            raise ValueError("bad ticker")
        cmd["skip"], cmd["on"] = t, bool(body.get("on", True))
    if not cmd:
        raise ValueError("expected kill, flatten or skip")
    cmd.update(seq=time.time(), by=by, ts=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    c = sqlite3.connect(DB, timeout=10)
    try:
        c.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
        c.execute("INSERT OR REPLACE INTO kv VALUES('sa_cmd', ?)", (json.dumps(cmd),))
        c.commit()
    finally:
        c.close()
    return cmd
