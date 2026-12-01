"""Live closed paper trades -> ML training rows (PAPER ONLY, read-only).

Reads the stat-arb event journals (the always-on Render engine mirrors them to Postgres table sg_grid_trades under
namespaces statarb_paper = live book, statarb_shadow_A / _B / _C = shadow books) and pairs each OPEN event, which
carries the entry-time features, with its CLOSE event (outcome). Nothing here writes to any journal.

Training label (same as the research sample): y = 1 if the trade exited at its z target ('target (z back)'),
0 if it hit a z stop / time stop / $ stop. Administrative closes (kill switch, daily-loss kill) are not signal
outcomes and are dropped.

Sources and why they may or may not be used:
  live  = namespace statarb_paper: the live paper book, entry features recorded at the decision bar.
  A, B  = hourly shadow books (same hourly signals, different stops / ML filter). Features come from their own open
          event, or for B from the matching 'ml' event. Rows without features are skipped (they cannot be recomputed
          honestly without that bar's full history).
  C     = 30-minute shadow book: its entries are on a different bar clock than the 60-minute features the model was
          built on, so it is counted but never used for training.
One signal is often taken by several books at once; those duplicates are collapsed (live > A > B) so the same
entry is not counted two or three times.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

NS_SOURCE = {"statarb_paper": "live", "statarb_shadow_A": "A", "statarb_shadow_B": "B", "statarb_shadow_C": "C"}
TRAIN_SOURCES = ("live", "A", "B")                 # priority order for de-duplication
ADMIN_REASONS = {"kill", "daily loss kill"}        # flattening, not a signal outcome
TARGET_REASON = "target (z back)"
ML_JOIN_S = 600.0                                  # an 'ml' event this close before the open belongs to it


def _ts(s) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def pair_events(ns: str, events: list[tuple[int, str, dict]]) -> tuple[list[dict], dict]:
    """events = [(id, ts, event_dict)] of one namespace in id order. Returns (closed trades, counts)."""
    src = NS_SOURCE.get(ns, ns)
    opens: dict[str, dict] = {}
    last_ml: dict[str, dict] = {}
    rows, cnt = [], {"opens": 0, "closes": 0, "closed_with_features": 0, "admin_closes": 0, "unmatched_closes": 0}
    for _id, ts, e in events:
        k = e.get("type")
        if k == "ml" and e.get("features"):
            last_ml[e.get("pair")] = dict(e, _ts=_ts(e.get("ts") or ts))
        elif k == "open":
            cnt["opens"] += 1
            feats = e.get("features")
            if not feats:                                          # shadow B: features sit on the preceding 'ml' event
                m = last_ml.get(e.get("pair"))
                t0, t1 = (m or {}).get("_ts"), _ts(e.get("ts") or ts)
                if m and t0 and t1 and 0 <= (t1 - t0).total_seconds() <= ML_JOIN_S and m.get("side") == e.get("side"):
                    feats = m.get("features")
            opens[e["pair"]] = dict(e, features=feats or None, _id=_id)
        elif k == "close":
            cnt["closes"] += 1
            o = opens.pop(e.get("pair"), None)
            if o is None:
                cnt["unmatched_closes"] += 1
                continue
            if e.get("reason") in ADMIN_REASONS:
                cnt["admin_closes"] += 1
                continue
            if not o.get("features"):
                continue
            cnt["closed_with_features"] += 1
            row = dict(o["features"])                              # model features first; bookkeeping fields win on a clash
            row.update(source=src, ns=ns, pair=e["pair"], side=int(e.get("side") or o.get("side") or 0),
                       entry_ts=o.get("ts") or e.get("entry_ts"), exit_ts=e.get("ts") or ts,
                       pnl=float(e.get("pnl") or 0.0), reason_txt=e.get("reason"),
                       y=int(e.get("reason") == TARGET_REASON), core=str(e["pair"]).endswith("/QQQ"))
            rows.append(row)
    return rows, cnt


def read_sqlite(path: str, ns: str) -> list[tuple[int, str, dict]]:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return [(i, t, json.loads(d)) for i, t, d in
                c.execute("SELECT id, ts, data FROM trades WHERE data LIKE '{\"type\": \"open\"%' OR data LIKE '{\"type\": \"close\"%' "
                          "OR data LIKE '{\"type\": \"ml\"%' ORDER BY id")]
    finally:
        c.close()


def read_postgres(url: str) -> dict[str, list[tuple[int, str, dict]]]:
    """SELECT only. Works with a read-only role."""
    import psycopg
    out: dict[str, list] = {ns: [] for ns in NS_SOURCE}
    with psycopg.connect(url, connect_timeout=20) as c, c.cursor() as cur:
        cur.execute("SELECT ns, id, ts, data FROM sg_grid_trades WHERE ns = ANY(%s) AND "
                    "(data LIKE '{\"type\": \"open\"%%' OR data LIKE '{\"type\": \"close\"%%' OR data LIKE '{\"type\": \"ml\"%%') "
                    "ORDER BY ns, id", (list(NS_SOURCE),))
        for ns, i, t, d in cur.fetchall():
            out[ns].append((int(i), t, json.loads(d)))
    return out


def collapse_duplicates(rows: list[dict]) -> tuple[list[dict], int]:
    """One entry = (pair, side, UTC hour of the entry). Books that took the same signal collapse to the best source."""
    rank = {s: i for i, s in enumerate(TRAIN_SOURCES)}
    best: dict[tuple, dict] = {}
    for r in rows:
        t = _ts(r["entry_ts"])
        key = (r["pair"], r["side"], t.strftime("%Y-%m-%dT%H") if t else r["entry_ts"])
        cur = best.get(key)
        if cur is None or rank[r["source"]] < rank[cur["source"]]:
            best[key] = r
    out = sorted(best.values(), key=lambda r: (r["entry_ts"], r["pair"]))
    return out, len(rows) - len(out)


def drop_research_overlap(rows: list[dict], research: list[tuple[str, int, datetime]], tol_h: float = 2.0) -> tuple[list[dict], int]:
    """Drop live rows the research simulation already contains: same pair & side, decision bar within tol_h hours.
    research = [(pair, side, bar_timestamp)]."""
    idx: dict[tuple, list[datetime]] = {}
    for p, s, t in research:
        idx.setdefault((p, int(s)), []).append(t)
    keep, dropped = [], 0
    for r in rows:
        t = _ts(r["entry_ts"])
        near = t is not None and any(abs((t - u).total_seconds()) <= tol_h * 3600 for u in idx.get((r["pair"], r["side"]), ()))
        if near:
            dropped += 1
        else:
            keep.append(r)
    return keep, dropped


def build(events_by_ns: dict[str, list[tuple[int, str, dict]]]) -> tuple[list[dict], dict]:
    """All namespaces -> (training-eligible closed trades de-duplicated, report counts per book)."""
    allrows, report = [], {}
    for ns, ev in events_by_ns.items():
        rows, cnt = pair_events(ns, ev)
        src = NS_SOURCE.get(ns, ns)
        report[src] = dict(cnt, used_for_training=0)
        if src in TRAIN_SOURCES:
            allrows += rows
        elif rows:
            report[src]["excluded_reason"] = "30-minute bars: features not comparable to the 60-minute model"
    rows, ndup = collapse_duplicates(allrows)
    for r in rows:
        report[r["source"]]["used_for_training"] += 1
    report["duplicates_collapsed"] = ndup
    return rows, report
