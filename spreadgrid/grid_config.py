"""Per-pair grid parameters for the live paper grid: validated, versioned, hot-reloaded.

File: config/grid_pairs.json
  version     increments on every change
  updated     UTC timestamp of the last change
  defaults    {param_set: {step, step_mode, target, stop, max_levels}} (the pre-registered rules)
  pairs       {ticker: {param_set: {enabled, step, step_mode, target, stop, max_levels, reanchor_seq,
                                    mode?, kind?, zone?, range_stop?}}}
              mode "trend" (default when absent: the original rule, $ target / stop) or "revert" (the
              classic buy-low / sell-high grid of spreadgrid/revert_grid.py: take-profit at the adjacent
              level; kind qqq | qqq_inv | spread, zone anchored | rolling, range_stop true/false;
              target / stop are not used in revert mode)
  changelog   newest last: {version, ts, ticker, pset, changes {field: [old, new]}, apply_to_open, by}

Semantics (the engine reads the file on every bar when its mtime changes, no restart):
  * new step / target / stop / max_levels apply to NEW levels; open pairs keep the target and stop
    they were opened with, unless the change is saved with apply_to_open=true (then their target /
    stop are replaced too; entry prices never change).
  * a step or max_levels change re-draws the level ladder around the CURRENT anchor; open pairs stay
    open and exit on their own target / stop (or the next grid reset).
  * enabled=false stops new entries for that pair; open pairs run to their exits.
  * re-anchor (reanchor_seq + 1): at the next bar the anchor moves to the current QQQ price; open
    pairs are carried over and exit on their own target / stop / the next grid reset.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "config/grid_pairs.json"

# same values as grid_live.PARAM_SETS (kept here so validation has no engine import)
DEFAULTS = {"rule_60m": dict(step=0.02, step_mode="pct", target=16.0, stop=0.0, max_levels=8),
            "rule_fast": dict(step=0.005, step_mode="pct", target=4.0, stop=8.0, max_levels=4)}
TICKERS = ["MU", "AMD", "SNDK", "CRWV", "DELL", "LITE", "NVDA", "AVGO", "WDC", "STX"]
LIMITS = {"step_pct": (0.0005, 0.10), "step_usd": (0.25, 100.0), "target": (0.10, 500.0), "stop": (0.0, 1000.0),
          "max_levels": (1, 20), "qty": (1.0, 100.0), "trend_filter": (0.0, 10.0), "time_stop_bars": (0, 2000)}
FIELDS = ("enabled", "step", "step_mode", "target", "stop", "max_levels", "mode", "kind", "zone", "range_stop", "entries",
          "qty_ticker", "qty_qqq", "bond_filter", "trend_filter", "time_stop_bars")
CHOICES = {"mode": ("trend", "revert"), "kind": ("qqq", "qqq_inv", "spread"), "zone": ("follow", "anchored", "rolling")}
# mode "revert" defaults (user, 2026-11-30): beta-capture QQQ grid that follows the price like the reference
# bot (3 resting entries per side, re-centred every bar), fixed $ target per pair on the combined pair P&L,
# no stop / hold out of range, 1 share each leg; max_levels = max open pairs per side. Stocks only (no bonds).
REVERT_DEFAULTS = dict(kind="qqq", zone="follow", range_stop=False, entries=3)
REVERT_SELECTION = ROOT / "config/revert_selection.json"     # high-beta ticker set (research/beta_rank.py)


def revert_tickers() -> list[str]:
    """Default ticker set for mode "revert": beta >= 1.5 (60m and daily) and dollar beta per share > 1,
    i.e. 1 ticker share moves more dollars than 1 QQQ share. Paper research; not wired into live engines."""
    try:
        return list(json.loads(REVERT_SELECTION.read_text())["selected"])
    except Exception:  # noqa: BLE001
        return ["MU", "LITE", "AMD", "DELL"]


def fresh() -> dict:
    return {"version": 1, "updated": _now(), "defaults": copy.deepcopy(DEFAULTS),
            "pairs": {t: {ps: dict(enabled=True, reanchor_seq=0, **d) for ps, d in DEFAULTS.items()} for t in TICKERS},
            "changelog": [{"version": 1, "ts": _now(), "ticker": "*", "pset": "*", "changes": {"init": [None, "defaults"]},
                           "apply_to_open": False, "by": "system"}]}


def load(path: Path | None = None) -> dict:
    path = Path(path or PATH)
    if not path.exists():
        cfg = fresh()
        save(cfg, path)
        return cfg
    cfg = json.loads(Path(path).read_text())
    for t in TICKERS:                                   # tolerate added tickers / param sets
        for ps, d in DEFAULTS.items():
            cfg.setdefault("pairs", {}).setdefault(t, {}).setdefault(ps, dict(enabled=True, reanchor_seq=0, **d))
    return cfg


def save(cfg: dict, path: Path | None = None) -> None:
    """Atomic write (temp file + rename), so the engine never reads a half-written file."""
    path = Path(path or PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".grid_pairs.", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=1)
    os.replace(tmp, path)


def validate(ticker: str, pset: str, upd: dict) -> tuple[dict, list[str]]:
    """Returns (clean values, errors). Only known fields; numbers range-checked."""
    errs, out = [], {}
    if ticker not in TICKERS:
        errs.append(f"unknown ticker {ticker!r}")
    if pset not in DEFAULTS:
        errs.append(f"unknown param set {pset!r}")
    extra = set(upd) - set(FIELDS) - {"apply_to_open", "_cur_mode"}
    if extra:
        errs.append(f"unknown fields {sorted(extra)}")
    mode = upd.get("step_mode")
    if mode is not None:
        if mode not in ("pct", "usd"):
            errs.append("step_mode must be 'pct' or 'usd'")
        else:
            out["step_mode"] = mode

    def num(k, lo, hi, integer=False):
        if k not in upd or upd[k] is None or upd[k] == "":
            return
        try:
            v = float(upd[k])
        except (TypeError, ValueError):
            errs.append(f"{k} must be a number"); return
        if v != v or v in (float("inf"), float("-inf")):
            errs.append(f"{k} must be finite"); return
        if integer and v != int(v):
            errs.append(f"{k} must be a whole number"); return
        if not lo <= v <= hi:
            errs.append(f"{k} must be between {lo:g} and {hi:g}"); return
        out[k] = int(v) if integer else v

    if "step" in upd:
        m = mode or upd.get("_cur_mode", "pct")
        lo, hi = LIMITS["step_pct"] if m == "pct" else LIMITS["step_usd"]
        num("step", lo, hi)
    num("target", *LIMITS["target"])
    num("stop", *LIMITS["stop"])
    num("max_levels", *LIMITS["max_levels"], integer=True)
    num("entries", 1, 10, integer=True)
    num("qty_ticker", *LIMITS["qty"])                  # per-step quantity of each leg (shares), new entries only
    num("qty_qqq", *LIMITS["qty"])
    num("trend_filter", *LIMITS["trend_filter"])       # x step; 0 = off
    num("time_stop_bars", *LIMITS["time_stop_bars"], integer=True)   # completed 60m session bars; 0 = off
    for b in ("enabled", "range_stop", "bond_filter"):
        if b in upd:
            if not isinstance(upd[b], bool):
                errs.append(f"{b} must be true or false")
            else:
                out[b] = upd[b]
    for k, opts in CHOICES.items():
        if k in upd and upd[k] is not None:
            if upd[k] not in opts:
                errs.append(f"{k} must be one of {', '.join(opts)}")
            else:
                out[k] = upd[k]
    if "stop" in out and 0 < out["stop"] < 0.10:
        errs.append("stop must be 0 (off) or at least 0.10")
    return out, errs


def apply_update(cfg: dict, ticker: str, pset: str, upd: dict, by: str = "dashboard") -> tuple[dict, list[str]]:
    cur = cfg["pairs"][ticker][pset] if ticker in cfg.get("pairs", {}) and pset in cfg["pairs"][ticker] else {}
    clean, errs = validate(ticker, pset, {**upd, "_cur_mode": cur.get("step_mode", "pct")} if "step" in upd else upd)
    if errs:
        return cfg, errs
    if "step_mode" in clean and "step" not in clean:
        return cfg, ["changing step_mode needs a step in the new units"]
    changes = {k: [cur.get(k), v] for k, v in clean.items() if cur.get(k) != v}
    apply_open = bool(upd.get("apply_to_open"))
    if not changes and not apply_open:
        return cfg, ["no change"]
    cur.update(clean)
    if apply_open:
        cur["apply_open_seq"] = cur.get("apply_open_seq", 0) + 1
    _bump(cfg, ticker, pset, changes, apply_open, by)
    return cfg, []


def request_reanchor(cfg: dict, ticker: str, pset: str, by: str = "dashboard") -> tuple[dict, list[str]]:
    tickers = TICKERS if ticker == "*" else [ticker]
    psets = list(DEFAULTS) if pset == "*" else [pset]
    errs = [f"unknown ticker {ticker!r}" for t in tickers if t not in TICKERS] + \
           [f"unknown param set {pset!r}" for p in psets if p not in DEFAULTS]
    if errs:
        return cfg, errs
    for t in tickers:
        for p in psets:
            cfg["pairs"][t][p]["reanchor_seq"] = cfg["pairs"][t][p].get("reanchor_seq", 0) + 1
    _bump(cfg, ticker, pset, {"reanchor": [None, "current QQQ price at next bar"]}, False, by)
    return cfg, []


def _bump(cfg, ticker, pset, changes, apply_open, by):
    cfg["version"] = int(cfg.get("version", 0)) + 1
    cfg["updated"] = _now()
    cfg.setdefault("changelog", []).append({"version": cfg["version"], "ts": cfg["updated"], "ticker": ticker, "pset": pset,
                                            "changes": changes, "apply_to_open": apply_open, "by": by})
    cfg["changelog"] = cfg["changelog"][-500:]


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
