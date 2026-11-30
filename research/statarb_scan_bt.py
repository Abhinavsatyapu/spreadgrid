"""Backtest of the continuous pair scanner (spreadgrid/statarb_scan.py) with walk-forward pair selection:
the scanner re-scores every pair once per session day (every 7 bars) on the trailing 900 bars only, the
active set evolves with its caps and hysteresis, and a pair may open NEW trades only while active; open
trades always run to their own exit / stop. Trading rule = the selected v2 rule (unchanged).
Scanner thresholds are fixed a priori (literature values), not tuned, so they add no trials.
Variants: core17 (fixed QQQ list, = live v2), scan_all (scanner on the whole liquid universe),
scan_qqq (scanner, stock-vs-QQQ only), core+scan (core always on + up to 12 scanner pairs).
Sizing: 1:1 shares for stock-vs-QQQ (your rule), equal dollars ($500 + $500) for stock-vs-stock.
Liquidity: median trades per 15m candle on Hyperliquid >= 20 (from the recorded candle file: that file
covers Oct-Nov 2026 only, a mild look-ahead on WHICH names are liquid, stated in the report).
    -> results/statarb_scan_bt.json, results/statarb_scan_trades.csv, results/statarb_scan_log.csv"""
from __future__ import annotations

import json
import multiprocessing as mp
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import statarb_v2 as M  # noqa: E402
from spreadgrid import statarb2 as S  # noqa: E402
from spreadgrid import statarb_scan as SC  # noqa: E402

EVERY = 7
MIN_LIQ = 20.0
RISK = dict(usd_stop=150.0, max_open=8)
_G = {}


def liquid_universe(px):
    cd = pd.read_csv(ROOT / "data/ticks/candles_15m.csv.gz", index_col=0)
    liq = {c[:-3]: float(v) for c, v in cd[[c for c in cd.columns if c.endswith("__n")]].median().items()}
    U = json.load(open(ROOT / "config/perp_universe.json"))["map"]
    syms = [c for c in px.columns if c in U and c not in SC.EXCLUDE and liq.get(c, 0) >= MIN_LIQ
            and px[c].notna().sum() > 1500]
    return syms + ["QQQ"], liq


def _scan_job(t):
    LP = _G["LP"]
    w = SC.RULES["win"]
    lp = {s: LP[s][t - w:t] for s in LP}
    sc = SC.scan(lp, _G["rules"])
    return t, sc


def main():
    t0 = time.time()
    M.D = D = M.Data()
    syms, liq = liquid_universe(D.px)
    LP = {s: np.log(D.px[s].astype(float).ffill(limit=3).to_numpy()) for s in syms}
    _G.update(LP=LP, rules=SC.RULES)
    times = list(range(D.oos0, D.n, EVERY))
    print(f"{len(syms)} liquid symbols, {len(times)} scans", flush=True)
    with mp.get_context("fork").Pool(7) as pool:
        scans = dict(pool.imap_unordered(_scan_job, times, chunksize=4))
    print(f"scans done {time.time() - t0:.0f}s", flush=True)
    core = {M.pid(p) for p in M.universe("qqq")}
    out = {"symbols": syms, "rules": SC.RULES, "every_bars": EVERY, "min_liq": MIN_LIQ, "variants": {}}
    for var in ("core17", "scan_all", "scan_qqq", "core+scan"):
        active, active_mask, log = {}, {}, []
        if var in ("core17", "core+scan"):
            for k in core:
                a, b = k.split("/")
                active[k] = dict(a=a, b=b)
        for i, t in enumerate(times):
            t1 = times[i + 1] if i + 1 < len(times) else D.n
            if var != "core17":
                sc = scans[t]
                if var == "scan_qqq":
                    sc = {k: v for k, v in sc.items() if v["b"] == "QQQ"}
                lp = {s: LP[s][t - SC.RULES["win"]:t] for s in LP}
                ck = core if var == "core+scan" else set()
                active, added, retired = SC.update_active(active, sc, lp, ck)
                log.append(dict(t=str(D.idx[t]), active=len(active), added=len(added), retired=len(retired),
                                qualified=sum(v["qualified"] for v in sc.values()), candidates=len(sc)))
            for k in active:
                active_mask.setdefault(k, np.zeros(D.n, bool))[t:t1] = True
        keys = sorted(active_mask)
        cols = {c: [] for c in ("A", "B", "Z", "al", "tm", "qa", "qb")}
        v = M.START_RULE
        for k in keys:
            a, b = k.split("/")
            A = D.px[a].astype(float).ffill().to_numpy(); B = D.px[b].astype(float).ffill().to_numpy()
            x, y = np.log(A), np.log(B)
            beta = S.BETA_FN[v["beta"]](x, y, S.BETA_W[v["beta"]])
            z = S.zscore(x, y, beta, v["L"])
            hl = S.rolling_half_life(x, y, beta)
            mode = "shares" if b == "QQQ" else "dollar"
            qa, qb = S.shares_for(mode, A, B, beta, 1000.0)
            al = active_mask[k] & D.allow_bond & np.isfinite(A) & np.isfinite(B)
            for c, arr in zip(cols, (A, B, z, al, S.tmax_from_hl(hl, v["tk"], v["L"]), qa, qb)):
                cols[c].append(arr)
        st = lambda c: np.column_stack(cols[c])  # noqa: E731
        pnl, pa, en, T = S.simulate(st("A"), st("B"), st("Z"), st("al"), st("tm"), st("qa"), st("qb"), D.ty,
                                    start=D.oos0 - 1, z_in=v["z_in"], z_out=v["z_out"], z_stop=v["z_stop"],
                                    entry=v["entry"], max_open=RISK["max_open"], usd_stop=RISK["usd_stop"], **M.COST)
        T["pair"] = [keys[int(k)] for k in T.k]
        T["variant"] = var
        p = pnl.sum(1)
        s = M.stats(p, T)
        s["pairs_ever_active"] = len(keys)
        s["avg_active"] = round(float(np.mean([l["active"] for l in log])), 1) if log else len(core)
        s["per_pair"] = M.per_pair(T)[:25]
        s["equity"] = np.cumsum(p[D.oos0:])[::7].round(2).tolist()
        out["variants"][var] = s
        T.to_csv(ROOT / f"results/statarb_scan_trades_{var.replace('+', '_')}.csv", index=False)
        if log:
            pd.DataFrame(log).to_csv(ROOT / f"results/statarb_scan_log_{var.replace('+', '_')}.csv", index=False)
        print(var, {k: s[k] for k in ("trades", "net", "max_dd", "sharpe", "psr", "win_pct", "pairs_ever_active", "avg_active")}, flush=True)
    out["equity_ts"] = [str(D.idx[i]) for i in range(D.oos0, D.n, 7)]
    json.dump(M._clean(out), open(ROOT / "results/statarb_scan_bt.json", "w"), indent=1)
    print(f"done {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
