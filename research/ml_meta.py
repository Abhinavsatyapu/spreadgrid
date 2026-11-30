"""Rules-only vs rules + ML meta-label filter, purged walk-forward, same book as final_rules.py.

    python research/ml_meta.py      -> results/ml_meta.json, models/ (versioned live artifact)

Primary model = the live rules (config/live_rules.json). Events = every bar on which those rules
open a pair (ungated, all tickers). Label = triple barrier (+/-1.5 vol*sqrt(40), 40-bar horizon).
For each test year Y (2010-2026) each model is trained only on events whose label was known before
Y minus a 20-day embargo, then scores every bar of Y; the rules may only enter where p >= 0.5.
"""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import baselines_walkforward as B  # noqa: E402
from spreadgrid.ml import FEATURES, MetaModel, features, make_model, purged_kfold_score, triple_barrier  # noqa: E402
from spreadgrid.vector import (trend_mask, Costs, Rules, Sizing, add_diagnostics, cap_open_pairs, rolling_gate_mask,  # noqa: E402
                               rolling_spread, simulate, summary)

CAP, THR, EMBARGO = 10, 0.5, 20
YEARS = range(2010, 2027)
COSTS = Costs.equities()
KINDS = ["logit", "rf", "lgbm", "sgd"]
_PX = None


def _prep(t):
    s = add_diagnostics(rolling_spread(_PX[t], _PX["QQQ"], 252), 252)
    f = features(s, _PX["QQQ"], _PX.get("IEF"))
    return t, s.loc["2001":], f.loc["2001":]


def load_rules():
    lr = json.load(open(ROOT / "config/live_rules.json"))
    return Rules(**lr["rules"]), Sizing(lr["sizing"], unit_notional=10_000, rebalance_band=lr["rebalance_band"])


def run_book(S, rules, siz, allow_ml=None, regime=None):
    pnl = {t: simulate(s, rules, siz, COSTS, regime=regime)["pnl"] for t, s in S.items() if s.z.notna().sum() > 300}
    P = pd.DataFrame(pnl).sort_index()
    mask = rolling_gate_mask(P)
    raw, zs = {}, {}
    for t in P:
        a = mask[t]
        if allow_ml is not None:
            a = a & allow_ml[t].reindex(a.index).fillna(True)
        raw[t] = simulate(S[t], rules, siz, COSTS, regime=regime, allow=a)["signal"]
        zs[t] = S[t].z
    capped = cap_open_pairs(raw, CAP, zs)
    tot, trades = 0.0, []
    for t, d in capped.items():
        r = simulate(S[t], rules, siz, COSTS, signal=d)
        tot = tot + r["pnl"].reindex(P.index).fillna(0.0)
        if len(r["trades"]):
            trades.append(r["trades"].assign(ticker=t))
    tr = pd.concat(trades) if trades else pd.DataFrame(columns=["pnl", "closed"])
    return tot, tr


def stats(tot, tr):
    s = summary(tot.loc["2010":])
    tr = tr[pd.to_datetime(tr.closed) >= "2010-01-01"] if len(tr) else tr
    return {"sharpe": round(s["sharpe"], 3), "pnl": round(s["pnl"]), "max_dd_usd": round(s["max_dd_usd"]),
            "losing_years": s["losing_years"], "trades": int(len(tr)),
            "win_rate": round(float((tr.pnl > 0).mean()), 3) if len(tr) else None,
            "avg_trade": round(float(tr.pnl.mean()), 1) if len(tr) else None, "yearly": s["yearly"]}


def main():
    t0 = time.time()
    global _PX
    _PX = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True).loc["2000":]
    uni = [c for c in _PX.columns if c not in B.ETFS and _PX[c].notna().sum() > 600]
    with ProcessPoolExecutor(os.cpu_count(), mp_context=mp.get_context("fork")) as ex:
        prep = list(ex.map(_prep, uni))
    S = {t: s for t, s, _ in prep}
    Fe = {t: f for t, _, f in prep}
    rules, siz = load_rules()
    q = _PX["QQQ"]
    regime = trend_mask(q, 200)
    rows = []
    for t, s in S.items():
        d = simulate(s, rules, siz, COSTS, regime=regime)["signal"]
        prev = d.shift(1).fillna(0)
        labs = []
        for sd in (1, -1):                              # two-sided rules: label each entry in its own direction
            ent = d.index[(d == sd) & (prev != sd)]
            if len(ent):
                labs.append(triple_barrier(s, ent, side=sd))
        lab = pd.concat([x for x in labs if len(x)]).sort_index() if any(len(x) for x in labs) else pd.DataFrame()
        if not len(lab):
            continue
        rows.append(pd.concat([Fe[t].reindex(lab.index), lab], axis=1).assign(ticker=t))
    ev = pd.concat(rows).sort_index()
    ev = ev[ev.index >= "2002-01-01"]
    X, y, t1 = ev[FEATURES], ev["label"].astype(int), pd.to_datetime(ev["t1"])
    print(f"{len(ev)} events, base hit rate {y.mean():.3f}, prep {time.time() - t0:.0f}s", flush=True)
    out = {"events": int(len(ev)), "base_rate": round(float(y.mean()), 3), "features": FEATURES,
           "threshold": THR, "embargo_days": EMBARGO, "cap": CAP, "rules": rules.key(), "models": {}}
    tot0, tr0 = run_book(S, rules, siz, regime=regime)
    out["rules_only"] = stats(tot0, tr0)
    print("rules-only", {k: v for k, v in out["rules_only"].items() if k != "yearly"}, flush=True)
    from sklearn.metrics import roc_auc_score
    for kind in KINDS:
        tk = time.time()
        allow = {t: pd.Series(True, index=S[t].index) for t in S}
        p_ev = pd.Series(np.nan, index=ev.index)
        for Y in YEARS:
            start = pd.Timestamp(f"{Y}-01-01")
            tr = (t1 < start - pd.Timedelta(days=EMBARGO)).to_numpy()
            if tr.sum() < 200:
                continue
            m = make_model(kind).fit(X[tr], y[tr])
            te = (ev.index >= start) & (ev.index < pd.Timestamp(f"{Y + 1}-01-01"))
            if te.any():
                p_ev[te] = m.predict_proba(X[te])[:, 1]
            for t in S:
                f = Fe[t].loc[str(Y):str(Y)]
                if len(f):
                    allow[t].loc[f.index] = m.predict_proba(f)[:, 1] >= THR
        mask = p_ev.notna() & (ev.index >= "2010-01-01")
        yy, pp = y[mask], p_ev[mask]
        took = pp >= THR
        totm, trm = run_book(S, rules, siz, allow_ml=allow, regime=regime)
        res = {"oos_auc": round(float(roc_auc_score(yy, pp)), 3) if yy.nunique() > 1 else None,
               "precision": round(float(yy[took].mean()), 3) if took.any() else None,
               "base_rate_oos": round(float(yy.mean()), 3), "take_rate": round(float(took.mean()), 3),
               "purged_kfold_auc": round(purged_kfold_score(X, y, t1, kind, 5, EMBARGO), 3),
               "book": stats(totm, trm), "seconds": round(time.time() - tk, 1)}
        out["models"][kind] = res
        print(kind, {k: v for k, v in res.items() if k != "book"},
              {k: v for k, v in res["book"].items() if k != "yearly"}, flush=True)
    best = max(out["models"], key=lambda k: out["models"][k]["book"]["sharpe"])
    # enable only if the model both improves the book AND actually separates winners (purged AUC >= 0.53,
    # the same bar `ml-train` uses); a Sharpe edge with AUC ~0.5 is noise
    auc = out["models"][best].get("oos_auc") or 0.0
    beats = out["models"][best]["book"]["sharpe"] > out["rules_only"]["sharpe"] and auc >= 0.53
    out["winner"], out["ml_enabled_live"] = best, bool(beats)
    mm = MetaModel(kind=best, threshold=THR, oos={**{k: v for k, v in out["models"][best].items() if k != "book"},
                                                   "book_sharpe": out["models"][best]["book"]["sharpe"],
                                                   "rules_only_sharpe": out["rules_only"]["sharpe"],
                                                   "enabled": bool(beats)})
    mm.fit(X, y)
    path = mm.save(ROOT / "models")
    out["artifact"] = str(path.relative_to(ROOT))
    out["runtime_s"] = round(time.time() - t0, 1)
    json.dump(out, open(ROOT / "results/ml_meta.json", "w"), indent=1, default=str)
    print("winner", best, "enabled live:", beats, "artifact", out["artifact"], "runtime", out["runtime_s"])


if __name__ == "__main__":
    main()
