"""Light helpers shared by the shadow books and the /statarb API (no numpy / numba imports)."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CFG_PATH = ROOT / "config/statarb_shadow.json"


def load_cfg(path: Path = CFG_PATH) -> list[dict]:
    try:
        return json.load(open(path)).get("variants", [])
    except Exception:  # noqa: BLE001
        return []


def stats_from_journal(db, lock, equity_now: float) -> dict:
    """trades / win rate / net / max DD / PF of a paper book from its journal (closes + equity rows)."""
    with lock:
        cl = [json.loads(r[0]) for r in db.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"close\"%'").fetchall()]
        eq = [r[0] for r in db.execute("SELECT equity FROM equity WHERE book='total' ORDER BY ts").fetchall()]
    pn = [float(c.get("pnl") or 0.0) for c in cl]
    w = [x for x in pn if x > 0]
    lo = [x for x in pn if x <= 0]
    pk, dd = 0.0, 0.0
    for v in eq + [equity_now]:
        if v is None:
            continue
        pk = max(pk, v)
        dd = min(dd, v - pk)
    return dict(trades=len(pn), wins=len(w), win_pct=round(100 * len(w) / len(pn), 1) if pn else None,
                net=round(equity_now, 2), realized=round(sum(pn), 2), max_dd=round(dd, 2),
                pf=round(sum(w) / -sum(lo), 2) if lo and sum(lo) < 0 else None,
                avg_win=round(sum(w) / len(w), 2) if w else None, avg_loss=round(sum(lo) / len(lo), 2) if lo else None)
