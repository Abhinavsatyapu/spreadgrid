"""Stage 2: refine the best robust baseline family and choose the live rules by walk-forward.

    python research/final_rules.py      -> results/final_rules.json, config/live_rules.json

Every rule set below is run as a REAL book: rolling gate (trailing Sharpe >= 0.3 before each year),
at most CAP pairs open at once (first come, ties by |z|), $10k per pair, equity costs. The published
baselines are re-run under the same book so the comparison table is like for like.
Walk-forward: for test year Y the refinement grid is ranked on years < Y (expanding) and the best
set trades Y. The set picked for the NEXT year (trained on everything) becomes the live rules.
"""
from __future__ import annotations

import itertools
import json
import multiprocessing as mp
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import baselines_walkforward as B  # noqa: E402
from spreadgrid.vector import (trend_mask, Costs, Rules, Sizing, cap_open_pairs, rolling_gate_mask, rolling_spread,  # noqa: E402
                               sharpe, simulate, summary)

CAP = 10
COSTS = Costs.equities()
_SIG, _REG = {}, None


def refine_grid():
    g = []
    for sd, e, x, c, h, r, sz, band in itertools.product(
            ["long", "both"], [0.75, 1.0, 1.5], [0.0, 0.25, 0.5], [1, 3], [0, 126], [0, 200],
            ["notional", "beta"], [0.0, 0.25]):
        if x >= e:
            continue
        g.append(("ols252", Rules(mode="momentum", side=sd, entry_z=e, exit_z=x, confirm=c, max_hold=h,
                                  regime_ma=r), sz, band))
    return g


def book(args):
    sk, rules, sz, band = args[:4]
    costs = args[4] if len(args) > 4 else COSTS
    siz = Sizing(sz, unit_notional=10_000, rebalance_band=band)
    pnl, raw, zs = {}, {}, {}
    for t, sigs in _SIG.items():
        s = sigs.get(sk)
        if s is None or s.z.notna().sum() < 300:
            continue
        r = simulate(s, rules, siz, costs, regime=_REG)
        pnl[t] = r["pnl"]
    P = pd.DataFrame(pnl).sort_index()
    mask = rolling_gate_mask(P)
    for t in P:
        s = _SIG[t][sk]
        raw[t] = simulate(s, rules, siz, costs, regime=_REG, allow=mask[t])["signal"]
        zs[t] = s.z
    capped = cap_open_pairs(raw, CAP, zs)
    tot, ntr, wins = 0.0, 0, 0
    nopen = 0
    trades = []
    for t, d in capped.items():
        r = simulate(_SIG[t][sk], rules, siz, costs, signal=d)
        tot = tot + r["pnl"].reindex(P.index).fillna(0.0)
        nopen = nopen + (d.reindex(P.index).fillna(0) != 0).astype(int)
        tr = r["trades"]
        ntr += len(tr)
        wins += int((tr.pnl > 0).sum())
        if len(tr):
            tr = tr.assign(ticker=t)
            trades.append(tr[["ticker", "opened", "closed", "side", "pnl"]])
    return tot, ntr, wins, nopen, (pd.concat(trades) if trades else pd.DataFrame())


def main():
    t0 = time.time()
    px = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True).loc["2000":]
    uni = [c for c in px.columns if c not in B.ETFS and px[c].notna().sum() > 600]
    global _SIG, _REG
    fams = B.families()
    published = [(f, v[0]) for f, v in fams.items()]
    grid = refine_grid()
    keys = sorted({sk for _, (sk, _, _) in published} | {"ols252"})
    B._init(px)
    with ProcessPoolExecutor(os.cpu_count(), mp_context=mp.get_context("fork"), initializer=B._init, initargs=(px,)) as ex:
        _SIG = dict(ex.map(B._signals_for, uni, [keys] * len(uni)))
    q = px["QQQ"]
    _REG = trend_mask(q, 200)                           # QQQ above its 200d MA (NaN-safe; see vector.trend_mask)
    runs = [(sk, r, sz, 0.0) for _, (sk, r, sz) in published] + grid
    perp_run = (published[0][1][0], published[0][1][1], published[0][1][2], 0.0, Costs.perps())
    with ProcessPoolExecutor(os.cpu_count(), mp_context=mp.get_context("fork")) as ex:
        res = list(ex.map(book, runs + [perp_run], chunksize=4))
    res_perp = res.pop()
    print(f"{len(runs)} books ({len(uni)} tickers, cap {CAP}) in {time.time() - t0:.1f}s", flush=True)
    period = slice(str(B.TEST_START), None)
    years = range(B.TEST_START, 2027)
    out = {"cap": CAP, "universe": len(uni), "costs": asdict(COSTS), "n_grid": len(grid), "table": [],
           "runtime_s": None}

    def row(name, k, pnl=None):
        tot, ntr, wins, nopen, _ = res[k]
        x = tot.loc[period] if pnl is None else pnl
        s = summary(x, trades=ntr)
        return {"name": name, "rules": runs[k][1].key() + f" size={runs[k][2]} band={runs[k][3]}",
                "sharpe": round(s["sharpe"], 3), "pnl": round(s["pnl"]), "max_dd_usd": round(s["max_dd_usd"]),
                "losing_years": s["losing_years"], "trades": ntr, "win_rate": round(wins / ntr, 3) if ntr else None,
                "max_pairs": int(nopen.loc[period].max())}
    for i, (f, _) in enumerate(published):
        out["table"].append(row(f"{f} (published params)", i))
    tot_p, ntr_p, wins_p, _, _ = res_perp
    sp_ = summary(tot_p.loc[period], trades=ntr_p)
    out["current_perp_costs"] = {"name": "CURRENT under HL perp costs + funding", "sharpe": round(sp_["sharpe"], 3),
                                 "pnl": round(sp_["pnl"]), "max_dd_usd": round(sp_["max_dd_usd"]), "trades": ntr_p,
                                 "losing_years": sp_["losing_years"], "costs": asdict(Costs.perps()),
                                 "win_rate": round(wins_p / ntr_p, 3) if ntr_p else None}
    out["current_since_2015"] = {k: v for k, v in summary(res[0][0].loc["2015":]).items() if k != "yearly"}
    g0 = len(published)
    gbooks = [res[k][0].loc[str(B.FIRST_TRAIN):] for k in range(g0, len(runs))]
    srs = [sharpe(b.loc[period]) for b in gbooks]
    best = int(np.nanargmax(srs))
    out["table"].append({**row("MOMENTUM refined, in-sample best (optimistic)", g0 + best),
                         "deflated_sharpe_prob": B.deflated_sharpe(srs[best], len(grid) + 334, len(gbooks[best].loc[period]),
                                                                   float(np.nanvar(srs)))})
    wf, picks = B.walk_forward(gbooks, years)
    s = summary(wf)
    tr_wf = sum(int(((res[g0 + i][4].closed.dt.year == y) if len(res[g0 + i][4]) else pd.Series([], dtype=bool)).sum())
                for y, i in picks.items())
    out["table"].append({"name": "MOMENTUM refined, WALK-FORWARD out-of-sample", "rules": "re-picked each year",
                         "sharpe": round(s["sharpe"], 3), "pnl": round(s["pnl"]), "max_dd_usd": round(s["max_dd_usd"]),
                         "losing_years": s["losing_years"], "trades": tr_wf, "yearly": s["yearly"]})
    out["wf_picks"] = {y: runs[g0 + i][1].key() + f" size={runs[g0 + i][2]} band={runs[g0 + i][3]}" for y, i in picks.items()}
    # What the walk-forward procedure would trade next year (trained on everything to date)
    nxt = int(np.nanargmax([sharpe(b.loc[str(B.FIRST_TRAIN):]) for b in gbooks]))
    sk, rules, sz, band = runs[g0 + nxt]
    out["wf_next_pick"] = {"rules": asdict(rules), "sizing": sz, "rebalance_band": band, "key": rules.key()}
    # DECISION: the refined walk-forward book did NOT beat the unrefined CURRENT rules out-of-sample
    # (compare the two table rows), so the live rules keep the CURRENT thresholds. Refinement only
    # goes live if its walk-forward Sharpe beats the published rule's.
    cur = out["table"][0]
    wf_row = out["table"][-1]
    if wf_row["sharpe"] > cur["sharpe"]:
        live_rules, live_sz, live_band, why = rules, sz, band, "walk-forward refined book beat CURRENT out-of-sample"
    else:
        live_rules, live_sz, live_band, why = published[0][1][1], published[0][1][2], 0.0, (
            f"walk-forward refined Sharpe {wf_row['sharpe']} <= CURRENT {cur['sharpe']}: keep CURRENT thresholds")
    out["live_rules"] = {"rules": asdict(live_rules), "sizing": live_sz, "rebalance_band": live_band, "cap": CAP,
                         "train": f"{B.FIRST_TRAIN}-2026", "key": live_rules.key(), "why": why}
    # stability: how often each rule component was picked
    comp = {}
    for y, i in picks.items():
        r = runs[g0 + i][1]
        for f in ("side", "entry_z", "exit_z", "confirm", "max_hold", "regime_ma"):
            comp.setdefault(f, {}).setdefault(str(getattr(r, f)), 0)
            comp[f][str(getattr(r, f))] += 1
        comp.setdefault("sizing", {}).setdefault(runs[g0 + i][2], 0)
        comp["sizing"][runs[g0 + i][2]] += 1
    out["pick_frequency"] = comp
    # sensitivity: neighbours of the live rule (robust plateau, not a spike)
    nb = [k for k in range(len(grid)) if grid[k][2] == sz and grid[k][3] == band and grid[k][1].side == rules.side
          and grid[k][1].regime_ma == rules.regime_ma and grid[k][1].max_hold == rules.max_hold]
    out["neighbourhood_sharpe"] = {grid[k][1].key(): round(srs[k], 3) for k in nb}
    json.dump(out, open(ROOT / "results/final_rules.json", "w"), indent=1, default=str)
    out["live_rules"]["sizing_note"] = ("'sizing' is the research/gate book (dollar-neutral $10k/leg). The live perp engine "
                                        "defaults to 1 share : 1 share (PerpParams.sizing='shares'); pass --sizing notional to match the backtest.")
    lr = dict(out["live_rules"], rules={k: (None if isinstance(v, float) and v != v else v)
                                         for k, v in out["live_rules"]["rules"].items()})
    # The live default is now the user's two-sided spec (research/two_sided.py writes config/live_rules.json);
    # this study's one-sided pick is kept as the selectable "momentum_long" option.
    (ROOT / "config/momentum_long_rules.json").write_text(json.dumps(lr, indent=1))
    # compact curves for the dashboard research tab (weekly cumulative P&L, drawdown, factors)
    def wk(x):
        c = x.loc[period].fillna(0.0).cumsum().resample("W-FRI").last()
        return {"t": [d.strftime("%Y-%m-%d") for d in c.index], "v": [round(float(v)) for v in c.values]}
    curves = {f"{f} (published)": wk(res[i][0]) for i, (f, _) in enumerate(published)}
    curves["MOMENTUM refined, walk-forward OOS"] = wk(wf)
    curves["MOMENTUM refined, in-sample best"] = wk(gbooks[best])
    lr_ = np.log(px[["MU", "QQQ", "IEF"]].dropna())
    r_ = lr_.diff()
    beta_mu = (r_["MU"].rolling(252).cov(r_["QQQ"]) / r_["QQQ"].rolling(252).var()).resample("W-FRI").last().loc["2005":]
    corr_ief = r_["IEF"].rolling(63).corr(r_["QQQ"]).resample("W-FRI").last().loc["2005":]
    sig_mu = _SIG.get("MU", {}).get("ols252")
    zmu = sig_mu.z.resample("W-FRI").last().loc["2015":] if sig_mu is not None else pd.Series(dtype=float)
    ser = lambda x: {"t": [d.strftime("%Y-%m-%d") for d in x.index], "v": [None if v != v else round(float(v), 3) for v in x.values]}
    json.dump({"books": curves, "beta_mu_qqq_252d": ser(beta_mu), "corr_ief_qqq_63d": ser(corr_ief), "z_mu": ser(zmu),
               "asof": str(px.index[-1].date())}, open(ROOT / "results/research_curves.json", "w"))
    # trades of the live rule (for the ML meta-labelling study)
    out["runtime_s"] = round(time.time() - t0, 1)
    txt = json.dumps(out, indent=1, default=str).replace(": NaN", ": null")
    (ROOT / "results/final_rules.json").write_text(txt)
    for r in out["table"]:
        print(f"{r['name'][:48]:48s} SR {r['sharpe']:6.2f} P&L {r['pnl']:+9d} DD {r['max_dd_usd']:+8d} trades {r['trades']}")
    print("CURRENT perp costs:", out["current_perp_costs"])
    print("live:", out["live_rules"]["key"], out["live_rules"]["sizing"], "|", out["live_rules"]["why"])
    print("picks:", json.dumps(out["pick_frequency"]))
    print("total", out["runtime_s"], "s")


if __name__ == "__main__":
    main()
