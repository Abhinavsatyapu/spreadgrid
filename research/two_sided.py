"""The user's original spec, tested as written: two-sided beta/z stat arb vs QQQ.

    python research/two_sided.py      -> results/two_sided.json

Spec (Claude rule card, conversation lines 606-640, and the user's prompts):
  z >= +1.0 -> BUY stock, SHORT QQQ;  z <= -1.0 -> SHORT stock, BUY QQQ;  in between: no trade.
  Exit when z is back inside +/-0.5 (a sign flip closes and may re-enter the other way at +/-1.0).
  Beta on a rolling 252-day window, sanity band 0.3-5; hedge resized only if beta moves >10% (beta sizing).
Variants: exit at 0.5 (default) vs exit at 0 (full reversion) vs a QQQ-trend filter (long stock only
above QQQ's 200-day MA, short stock only below) vs the previous one-sided (long-only) rule.
Sizing: 1 share : 1 share (default), $10k per leg, beta-hedged $10k (10% resize band).
Books: MU vs QQQ alone, and the gated universe (rolling trailing-Sharpe gate >= 0.3 from each rule's
own past P&L, at most 10 pairs open). Costs: Hyperliquid perps (4.5 bp fee + 3 bp slippage, funding
6.5%/yr paid on longs, 3%/yr received on shorts); the default is also shown under equity costs.
Out-of-sample evidence: (1) the rules are fixed from the spec, not fitted; (2) IS 2010-18 vs OOS
2019-26 split; (3) walk-forward selection among the variants (expanding window, yearly).
"""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from spreadgrid.vector import (trend_mask, Costs, Rules, Sizing, cap_open_pairs, rolling_gate_mask, rolling_spread,  # noqa: E402
                               sharpe, simulate, summary)

ETFS = {"QQQ", "SPY", "IEF", "TLT", "SMH", "XLK", "SOXX", "GLD", "SLV", "USO", "IWM", "DIA", "GDX", "URNM",
        "IGV", "MAGS"}
START = "2010-01-01"
CAP = 10
VARIANTS = {
    "TWO-SIDED exit ±0.5 (DEFAULT, user spec)": Rules(mode="momentum", side="both", entry_z=1.0, exit_z=0.5),
    "TWO-SIDED exit at z=0 (full reversion)": Rules(mode="momentum", side="both", entry_z=1.0, exit_z=0.0),
    "TWO-SIDED exit ±0.5 + QQQ trend filter": Rules(mode="momentum", side="both", entry_z=1.0, exit_z=0.5,
                                                   regime_ma=200, regime_side="both"),
    "ONE-SIDED long-only momentum (previous)": Rules(mode="momentum", side="long", entry_z=1.0, exit_z=0.5),
    # extra candidates for the walk-forward selection only
    "TWO-SIDED exit ±0.25": Rules(mode="momentum", side="both", entry_z=1.0, exit_z=0.25),
    "TWO-SIDED exit at z=0 + trend filter": Rules(mode="momentum", side="both", entry_z=1.0, exit_z=0.0,
                                                 regime_ma=200, regime_side="both"),
}
HEADLINE = list(VARIANTS)[:4]
DEFAULT = HEADLINE[0]
SIZINGS = {"1:1 shares": Sizing("shares", 1, 1), "$10k per leg": Sizing("notional", unit_notional=10_000),
           "beta-hedged $10k (10% band)": Sizing("beta", unit_notional=10_000, rebalance_band=0.10)}
_SIG, _REG = {}, None


def _sig(t):
    return t, rolling_spread(_PX[t], _PX["QQQ"], 252)


def book(args):
    name, sz_name, costs_name, tickers, gate = args
    rules, siz = VARIANTS[name], SIZINGS[sz_name]
    costs = Costs.perps() if costs_name == "perps" else Costs.equities()
    pnl, raw, zs = {}, {}, {}
    for t in tickers:
        s = _SIG.get(t)
        if s is None or s.z.notna().sum() < 300:
            continue
        pnl[t] = simulate(s, rules, siz, costs, regime=_REG)["pnl"]
    P = pd.DataFrame(pnl).sort_index()
    mask = rolling_gate_mask(P) if gate else pd.DataFrame(True, index=P.index, columns=P.columns)
    for t in P:
        raw[t] = simulate(_SIG[t], rules, siz, costs, regime=_REG, allow=mask[t])["signal"]
        zs[t] = _SIG[t].z.abs()
    capped = cap_open_pairs(raw, CAP if gate else 0, zs)
    tot = pd.Series(0.0, index=P.index)
    trades = []
    for t, d in capped.items():
        r = simulate(_SIG[t], rules, siz, costs, signal=d)
        tot = tot + r["pnl"].reindex(P.index).fillna(0.0)
        tr = r["trades"]
        if len(tr):
            trades.append(tr.assign(ticker=t)[["ticker", "opened", "closed", "side", "pnl"]])
    T = pd.concat(trades) if trades else pd.DataFrame(columns=["ticker", "opened", "closed", "side", "pnl"])
    return args, tot.loc[START:], T


def row(tot, T, lo=START, hi=None):
    x = tot.loc[lo:hi]
    tt = T[(T.closed >= pd.Timestamp(lo)) & ((T.closed <= pd.Timestamp(hi)) if hi else True)] if len(T) else T
    s = summary(x, trades=len(tt))
    return {"sharpe": round(s["sharpe"], 3), "pnl": round(s["pnl"]), "max_dd_usd": round(s["max_dd_usd"]),
            "trades": len(tt), "win_rate": round(float((tt.pnl > 0).mean()), 3) if len(tt) else None,
            "long_trades": int((tt.side > 0).sum()) if len(tt) else 0, "short_trades": int((tt.side < 0).sum()) if len(tt) else 0,
            "losing_years": s["losing_years"]}


def walk_forward(books: dict, first=2013):
    years = sorted({d.year for d in next(iter(books.values())).index if d.year >= first})
    out, picks = [], {}
    for y in years:
        best = max(books, key=lambda k: sharpe(books[k].loc[:f"{y - 1}-12-31"]) if len(books[k].loc[:f"{y - 1}-12-31"]) > 500 else -9)
        picks[y] = best
        out.append(books[best].loc[str(y):str(y)])
    return pd.concat(out), picks


def main():
    t0 = time.time()
    global _PX, _SIG, _REG
    _PX = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True).loc["2007":]
    uni = [c for c in _PX.columns if c not in ETFS and _PX[c].notna().sum() > 600]
    with ProcessPoolExecutor(os.cpu_count(), mp_context=mp.get_context("fork")) as ex:
        _SIG = dict(ex.map(_sig, uni, chunksize=4))
    q = _PX["QQQ"]
    _REG = trend_mask(q, 200)                       # NaN-safe (holiday rows in the shared panel)
    jobs = []
    for v in VARIANTS:
        for sz in SIZINGS:
            jobs.append((v, sz, "perps", ("MU",), False))
            jobs.append((v, sz, "perps", tuple(uni), True))
    for sz in SIZINGS:
        jobs.append((DEFAULT, sz, "equities", ("MU",), False))
        jobs.append((DEFAULT, sz, "equities", tuple(uni), True))
    with ProcessPoolExecutor(os.cpu_count(), mp_context=mp.get_context("fork")) as ex:
        res = {a: (tot, T) for a, tot, T in ex.map(book, jobs)}
    out = {"spec": {k: asdict(v) for k, v in VARIANTS.items()}, "universe": len(uni), "cap": CAP,
           "period": f"{START[:4]}-{str(_PX.index[-1].date())}", "costs": {"perps": asdict(Costs.perps()),
                                                                         "equities": asdict(Costs.equities())},
           "table": [], "wf": {}, "is_oos": [], "monthly_2026": {}}
    for book_name, tk, gate in (("MU vs QQQ", ("MU",), False), ("Gated universe (cap 10)", tuple(uni), True)):
        for sz in SIZINGS:
            for v in HEADLINE:
                tot, T = res[(v, sz, "perps", tk, gate)]
                out["table"].append({"book": book_name, "sizing": sz, "rules": v, "costs": "perps", **row(tot, T)})
                out["is_oos"].append({"book": book_name, "sizing": sz, "rules": v,
                                      "is_2010_18": row(tot, T, START, "2018-12-31")["sharpe"],
                                      "oos_2019_26": row(tot, T, "2019-01-01")["sharpe"]})
            tot, T = res[(DEFAULT, sz, "equities", tk, gate)]
            out["table"].append({"book": book_name, "sizing": sz, "rules": DEFAULT, "costs": "equities", **row(tot, T)})
            books = {v: res[(v, sz, "perps", tk, gate)][0] for v in VARIANTS}
            wf, picks = walk_forward(books)
            s = summary(wf)
            out["wf"][f"{book_name} | {sz}"] = {"sharpe": round(s["sharpe"], 3), "pnl": round(s["pnl"]),
                                                "max_dd_usd": round(s["max_dd_usd"]), "period": "2013-2026",
                                                "picks": {str(k): v for k, v in picks.items()}}
            tot, T = res[(DEFAULT, sz, "perps", tk, gate)]
            m = tot.loc["2026"].resample("ME").sum()
            out["monthly_2026"][f"{book_name} | {sz}"] = {d.strftime("%Y-%m"): {"pnl": round(float(v), 2),
                                                          "ret_pct_on_100k": round(float(v) / 1000, 3)} for d, v in m.items()}
            if book_name.startswith("Gated") and sz == "$10k per leg":
                c = tot.cumsum().resample("W-FRI").last()
                out["default_curve"] = {"t": [d.strftime("%Y-%m-%d") for d in c.index], "v": [round(float(x)) for x in c]}
                prev = res[(HEADLINE[3], sz, "perps", tk, gate)][0].cumsum().resample("W-FRI").last()
                out["previous_curve"] = {"t": [d.strftime("%Y-%m-%d") for d in prev.index], "v": [round(float(x)) for x in prev]}
    d = asdict(VARIANTS[DEFAULT])
    d = {k: (None if isinstance(v, float) and v != v else v) for k, v in d.items()}
    tbl = {(r["book"], r["sizing"], r["rules"], r["costs"]): r for r in out["table"]}
    g = tbl[("Gated universe (cap 10)", "$10k per leg", DEFAULT, "perps")]
    t = tbl[("Gated universe (cap 10)", "$10k per leg", HEADLINE[2], "perps")]
    live = {"rules": d, "sizing": "notional", "rebalance_band": 0.10, "cap": CAP, "key": VARIANTS[DEFAULT].key(),
            "name": "two_sided", "trend_filter_option": {"regime_ma": 200, "regime_side": "both"},
            "why": (f"User spec (two-sided beta/z stat arb, exit inside +/-0.5) is the default by request. Evidence, gated "
                    f"universe $10k/leg under perp costs: default Sharpe {g['sharpe']}, with the QQQ trend filter "
                    f"{t['sharpe']}; see results/two_sided.json."),
            "sizing_note": "'sizing' is the research/gate book. The live perp engine defaults to 1 share : 1 share; "
                           "--sizing notional / beta for $ legs."}
    (ROOT / "config/live_rules.json").write_text(json.dumps(live, indent=1))
    out["runtime_s"] = round(time.time() - t0, 1)
    (ROOT / "results/two_sided.json").write_text(json.dumps(out, indent=1, default=str).replace(": NaN", ": null"))
    for r in out["table"]:
        print(f"{r['book'][:10]:10s} {r['sizing'][:12]:12s} {r['costs'][:5]} {r['rules'][:40]:40s} SR {r['sharpe']:6.2f} "
              f"P&L {r['pnl']:+9d} DD {r['max_dd_usd']:+8d} tr {r['trades']:5d} (L{r['long_trades']}/S{r['short_trades']}) win {r['win_rate']}")
    for k, v in out["wf"].items():
        print("WF", k, v["sharpe"], v["pnl"], v["max_dd_usd"])
    for r in out["is_oos"]:
        print("IS/OOS", r["book"][:10], r["sizing"][:12], r["rules"][:40], r["is_2010_18"], r["oos_2019_26"])
    print(json.dumps(out["monthly_2026"], indent=0)[:3000])
    print("runtime", out["runtime_s"])


if __name__ == "__main__":
    main()
