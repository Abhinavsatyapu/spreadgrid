"""Retest on the EXACT recorded Hyperliquid tape: rebuild 100-trade and 1000-trade XYZ100 bars from
data/ticks/live/trades_*.csv[.gz] (+ older data/ticks/trades_*.csv), then evaluate every
QQQ-vs-ticker pair (1 share : 1 share, each pair its own grid) and rank them.

Per pair x clock:
  * anchored grid, the user's trend rule, with the two pre-registered parameter sets that the live
    paper engine runs (rule_60m, rule_fast). No parameter search -> these are honest OOS numbers for
    the period after they were fixed (Nov 30 2026).
  * beta_capture on that single pair (rules from config/tick_rules.json for the clock, both sides,
    no bond filter, 1 share each leg).
  * optional --wf: day-by-day walk-forward over a small grid (step x target x levels), trained on all
    earlier days only.
Statistics: P&L, trades, win rate, bp/trade, trade t-stat, Sharpe (daily if >= 5 days, else per bar,
annualized) with block-bootstrap 95% CI, PSR, and DSR deflated over every row tested.
The live paper journal (state/grid_paper.db) is summarized next to the replay for reconciliation.

    python research/retest_live_tape.py [--since 2026-11-30] [--wf] [--clocks 100,1000]
      -> results/live_retest.json and a ranked table on stdout
"""
from __future__ import annotations

import argparse
import glob
import itertools
import json
import math
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))
from edge_search import boot_ci, dsr_sr0, psr  # noqa: E402
from spreadgrid.anchored_grid import GridParams, run_grid  # noqa: E402
from spreadgrid.beta_capture import BCParams, Prepared, run as bc_run  # noqa: E402
from spreadgrid.grid_live import BOND_COIN, CLOCK_COIN, PAIRS, PARAM_SETS  # noqa: E402
from spreadgrid.tickbars import bars_from_trades  # noqa: E402
from spreadgrid.vector import Costs  # noqa: E402

COSTS = Costs.perps()


def load_tape(since=None):
    files = sorted(glob.glob(str(ROOT / "data/ticks/live/trades_*.csv*")) + glob.glob(str(ROOT / "data/ticks/trades_*.csv")))
    if not files:
        raise SystemExit("no tape recorded yet (data/ticks/live/)")
    coins = {CLOCK_COIN, BOND_COIN} | set(PAIRS.values())
    parts = []
    for f in files:
        d = pd.read_csv(f, usecols=["time_ms", "coin", "px", "sz", "tid"])
        parts.append(d[d["coin"].isin(coins)])
    tr = pd.concat(parts).drop_duplicates(["coin", "tid"]).sort_values("time_ms").reset_index(drop=True)
    if since:
        tr = tr[tr["time_ms"] >= pd.Timestamp(since, tz="UTC").value // 10 ** 6]
    return tr, files


def bars(tr, n):
    fac = json.load(open(ROOT / "data/ticks/factors.json"))["factors"]
    c2t = {CLOCK_COIN: "QQQ", BOND_COIN: "TLT", **{c: t for t, c in PAIRS.items()}}
    f = {"QQQ": fac.get("QQQ", 1.0), "TLT": fac.get("TLT", 1.0),
         **{t: (fac.get(t, 1.0) if PAIRS[t].startswith("xyz:") else 1.0) for t in PAIRS}}
    b = bars_from_trades(tr[["time_ms", "coin", "px"]], n, CLOCK_COIN, c2t, f)
    return b.drop(columns="_trades", errors="ignore")


def stats(pnl, T_pnl, T_gross, idx, bpy):
    days = pd.Series(pnl, index=idx).groupby(idx.date).sum()
    daily = len(days) >= 5
    x = days.to_numpy() if daily else np.asarray(pnl)
    ann = 252 if daily else bpy
    sd = x.std()
    bps = T_pnl / np.where(T_gross > 0, T_gross, np.nan) * 1e4
    return {"pnl": float(np.sum(pnl)), "trades": int(len(T_pnl)),
            "win_rate": float((T_pnl > 0).mean()) if len(T_pnl) else None,
            "avg_trade_usd": float(T_pnl.mean()) if len(T_pnl) else None,
            "avg_trade_bps": float(np.nanmean(bps)) if len(bps) else None,
            "trade_t": float(np.nanmean(bps) / (np.nanstd(bps, ddof=1) / math.sqrt(len(bps)))) if len(bps) > 2 else None,
            "sharpe": float(x.mean() / sd * math.sqrt(ann)) if sd > 0 else None,
            "sharpe_basis": "daily" if daily else "per bar", "sharpe_ci95": boot_ci(x, ann, block=2 if daily else 20),
            "sr_period": float(x.mean() / sd) if sd > 0 else float("nan"), "psr0": psr(x), "_x": x, "days": int(len(days))}


def grid_row(B, t, p: GridParams, bpy, window=None):
    if t not in B or B[t].notna().sum() < 10:
        return None
    P = B[[t]].ffill().to_numpy(float)
    Q = B["QQQ"].to_numpy(float)
    a0 = int(np.argmax(np.isfinite(P[:, 0])))
    w = window or (a0, len(Q) - 1)
    sel = np.zeros(len(Q), np.int64)
    pnl, T = run_grid(P, Q, sel, sel, p, COSTS, bpy, window=w)
    s = stats(pnl, T[:, 4], T[:, 5], B.index, bpy)
    s["pnl_risk_on_pairs"] = float(T[T[:, 3] > 0, 4].sum()); s["pnl_risk_off_pairs"] = float(T[T[:, 3] < 0, 4].sum())
    s["exits"] = {k: int((T[:, 7] == v).sum()) for k, v in (("target", 1), ("stop", 2), ("reset", 3), ("end", 4))}
    return s, pnl, T


def bc_row(B, t, clock, bpy):
    rules = json.load(open(ROOT / "config/tick_rules.json"))
    r = rules.get(str(clock), {}).get("params", {})
    if t not in B or B[t].notna().sum() < 50:
        return None
    p = BCParams.from_dict({**r, "top_k": 1, "bond_filter": False, "reverse": True, "sizing": "shares", "unit_shares": 1})
    win = min(p.beta_win, max(10, len(B) // 4))
    p.beta_win = win
    prep = Prepared(B[[t]].ffill(), B["QQQ"], B["TLT"].ffill() if "TLT" in B else None, win, min(p.z_win, win))
    res = bc_run(prep, p, COSTS, bpy)
    T = res.trades
    gross = (T["qs"].abs() * 0 + 1).to_numpy() if len(T) else np.array([])
    if len(T):
        P, Q = B[t].ffill().to_numpy(float), B["QQQ"].to_numpy(float)
        et = T["et"].astype(int).to_numpy()
        gross = P[et] + Q[et]
    s = stats(res.pnl.to_numpy(), T["pnl"].to_numpy() if len(T) else np.array([]), gross, B.index, bpy)
    if len(T):
        s["pnl_risk_on_pairs"] = float(T.loc[T["side"] > 0, "pnl"].sum()); s["pnl_risk_off_pairs"] = float(T.loc[T["side"] < 0, "pnl"].sum())
    return s


def wf_rows(B, t, bpy):
    """Day-by-day walk-forward: each day trades the combo with the best P&L on all earlier days."""
    combos = [GridParams(step=s, target=g, max_levels=k, stop=2 * g, fill="maker", mode="trend")
              for s, g, k in itertools.product((0.0025, 0.005, 0.01, 0.02), (2.0, 4.0, 8.0, 16.0), (2, 4, 8))]
    days = sorted(set(B.index.date))
    if len(days) < 4 or t not in B:
        return None
    oos = np.zeros(len(B)); Ts = []
    for d in days[2:]:
        tr = B.index.date < d
        best, bv = None, -1e18
        for c in combos:
            r = grid_row(B[tr], t, c, bpy)
            if r and r[0]["trades"] >= 3 and r[0]["pnl"] > bv:
                best, bv = c, r[0]["pnl"]
        if best is None:
            continue
        idx = np.flatnonzero(B.index.date == d)
        r = grid_row(B, t, best, bpy, window=(int(idx[0]), int(idx[-1])))
        if r:
            oos += r[1]; Ts.append(r[2])
    T = np.vstack(Ts) if Ts else np.zeros((0, 8))
    return stats(oos, T[:, 4], T[:, 5], B.index, bpy)


def live_journal():
    f = ROOT / "state/grid_paper.db"
    if not f.exists():
        return {}
    c = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
    rows = [json.loads(r[0]) for r in c.execute("SELECT data FROM trades")]
    snap = c.execute("SELECT v FROM kv WHERE k='grid_live'").fetchone()
    c.close()
    out = {}
    for r in rows:
        o = out.setdefault(r["book"], {"closed": 0, "realized": 0.0})
        o["closed"] += 1; o["realized"] += r["pnl"]
    if snap:
        for b in json.loads(snap[0])["books"]:
            out.setdefault(b["book"], {"closed": 0, "realized": 0.0})["equity_incl_open"] = b["equity"]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=None)
    ap.add_argument("--clocks", default="100,1000")
    ap.add_argument("--wf", action="store_true")
    a = ap.parse_args()
    tr, files = load_tape(a.since)
    span_d = (tr["time_ms"].max() - tr["time_ms"].min()) / 86400000
    info = {"files": len(files), "rows": int(len(tr)), "span_days": round(span_d, 2),
            "start_utc": str(pd.to_datetime(tr["time_ms"].min(), unit="ms")), "end_utc": str(pd.to_datetime(tr["time_ms"].max(), unit="ms")),
            "trades_per_coin": tr["coin"].value_counts().to_dict()}
    print(json.dumps(info, indent=1), file=sys.stderr)
    if span_d < 5:
        print(f"WARNING: only {span_d:.1f} days of tape; results are not meaningful until several weeks.", file=sys.stderr)
    rows = []
    for n in [int(x) for x in a.clocks.split(",")]:
        B = bars(tr, n)
        if len(B) < 20:
            print(f"{n}T: only {len(B)} bars, skipped", file=sys.stderr); continue
        bpy = len(B) / max(span_d, 1e-9) * 365
        for t in PAIRS:
            for ps, kw in PARAM_SETS.items():
                r = grid_row(B, t, GridParams(step=kw["step"], target=kw["target"], max_levels=kw["max_levels"], stop=kw["stop"],
                                              fill="maker", mode="trend"), bpy)
                if r:
                    rows.append({"pair": f"QQQ/{t}", "clock": f"{n}T", "strategy": f"grid {ps} (user's rule)", "bars": len(B), **r[0]})
            s = bc_row(B, t, n, bpy)
            if s:
                rows.append({"pair": f"QQQ/{t}", "clock": f"{n}T", "strategy": "beta_capture (1 pair)", "bars": len(B), **s})
            if a.wf:
                s = wf_rows(B, t, bpy)
                if s:
                    rows.append({"pair": f"QQQ/{t}", "clock": f"{n}T", "strategy": "grid walk-forward search (36 combos)", "bars": len(B), **s})
    srs = [r["sr_period"] for r in rows if r["sr_period"] == r["sr_period"]]
    sr0 = dsr_sr0(srs, max(2, len(rows))) if len(srs) > 1 else 0.0
    for r in rows:
        r["dsr"] = psr(r.pop("_x"), sr0)
    rows.sort(key=lambda r: (-(r["dsr"] if r["dsr"] == r["dsr"] else -1), -(r["sharpe"] or -1e9)))
    out = {"info": info, "trials": len(rows), "sr0_per_period": sr0, "rows": rows, "live_journal": live_journal(),
           "verdict_rule": "edge only if DSR >= 0.95 with >= 30 trades and >= 20 days of tape"}
    json.dump(out, open(ROOT / "results/live_retest.json", "w"), indent=1, default=str)
    print(f"{'#':>3} {'pair':10s} {'clock':6s} {'strategy':38s} {'P&L':>9s} {'trades':>6s} {'win':>5s} {'bp/tr':>7s} {'t':>6s} {'Sharpe':>7s} {'DSR':>5s}")
    f = lambda v, d=2: "-" if v is None or v != v else f"{v:.{d}f}"
    for i, r in enumerate(rows, 1):
        print(f"{i:3d} {r['pair']:10s} {r['clock']:6s} {r['strategy']:38s} {r['pnl']:9.2f} {r['trades']:6d} {f(r['win_rate'])!s:>5s} "
              f"{f(r['avg_trade_bps'], 1):>7s} {f(r['trade_t']):>6s} {f(r['sharpe']):>7s} {f(r['dsr']):>5s}")
    good = [r for r in rows if (r["dsr"] or 0) >= 0.95 and r["trades"] >= 30 and r["days"] >= 20]
    print("VERDICT:", "edge candidates: " + ", ".join(f"{r['pair']} {r['clock']} {r['strategy']}" for r in good) if good
          else "no pair passes (DSR >= 0.95, >= 30 trades, >= 20 days)")


if __name__ == "__main__":
    main()
