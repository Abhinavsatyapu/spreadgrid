"""Periodic retraining of the ML meta-filter (python -m spreadgrid ml-train; GitHub job weekly).

Data = (a) every entry the live rules would have taken on daily history across the universe, with
triple-barrier labels, plus (b) every closed LIVE paper trade (features stored at entry, label =
trade P&L > 0, weighted x3 so live behaviour counts more as it accumulates). The candidate model is
scored with a purged walk-forward over the last 5 years; it becomes the ACTIVE version only if its
out-of-sample AUC >= min_auc AND >= the currently active version's. Every candidate is saved with
its metrics (models/registry.json), so any version can be rolled back to.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import numpy as np
import pandas as pd

from .ml import FEATURES, MetaModel, features, purged_walk_forward, triple_barrier
from .perp_gate import live_rules
from .vector import Costs, Sizing, add_diagnostics, rolling_spread, simulate

log = logging.getLogger("spreadgrid.ml_train")
ROOT = Path(__file__).resolve().parents[1]
ETFS = {"QQQ", "SMH", "SPY", "IEF", "XLK", "SOXX", "TLT", "XBI", "XLE", "EWJ", "EWT", "EWY", "EWZ"}


def build_events(px: pd.DataFrame, hedge: str = "QQQ", bond: str = "IEF") -> pd.DataFrame:
    rules, sz = live_rules()
    rows = []
    for t in [c for c in px.columns if c not in ETFS and px[c].notna().sum() > 600]:
        s = add_diagnostics(rolling_spread(px[t], px[hedge], rules.lookback), rules.lookback)
        d = simulate(s, rules, Sizing(sz), Costs.equities())["signal"]
        ent = d.index[(d != 0) & (d.shift(1).fillna(0) == 0)]
        if not len(ent):
            continue
        lab = triple_barrier(s, ent, side=1)
        if len(lab):
            f = features(s, px[hedge], px[bond] if bond in px else None).reindex(lab.index)
            rows.append(pd.concat([f, lab], axis=1).assign(ticker=t, w=1.0))
    return pd.concat(rows).sort_index() if rows else pd.DataFrame()


def live_events(db: str) -> pd.DataFrame:
    from .journal import Journal
    if not Path(db).exists():
        return pd.DataFrame()
    rows = []
    for tr in Journal(db).trades(100_000):
        f = tr.get("features")
        if not f:
            continue
        t = pd.Timestamp(tr["opened"]).tz_localize(None).normalize()
        rows.append({**{k: f.get(k, np.nan) for k in FEATURES}, "t": t,
                     "t1": pd.Timestamp(tr["closed"]).tz_localize(None), "label": int(tr["pnl"] > 0),
                     "ticker": tr["ticker"], "w": 3.0})
    return pd.DataFrame(rows).set_index("t") if rows else pd.DataFrame()


def retrain(db: str = "state/perp_live.db", models_dir: str = "models", min_auc: float = 0.53,
            kind: str = "logit", px: pd.DataFrame | None = None) -> dict:
    from sklearn.metrics import roc_auc_score
    px = px if px is not None else pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True)
    ev = pd.concat([build_events(px.loc["2000":]), live_events(db)]).sort_index()
    X, y, t1 = ev[FEATURES], ev["label"].astype(int), pd.to_datetime(ev["t1"])
    last = int(ev.index.max().year)
    years = range(last - 4, last + 1)
    p = purged_walk_forward(X, y, t1, years, kind)
    m = p.notna()
    auc = float(roc_auc_score(y[m], p[m])) if m.sum() > 50 and y[m].nunique() > 1 else float("nan")
    cur = MetaModel.load(ROOT / models_dir)
    cur_auc = (cur.oos or {}).get("wf_auc_5y", float("nan")) if cur else float("nan")
    passes = auc == auc and auc >= min_auc and not (cur_auc == cur_auc and auc < cur_auc)
    mm = MetaModel(kind=kind, oos={"wf_auc_5y": round(auc, 4), "n_events": int(len(ev)),
                                   "n_live": int((ev.w > 1).sum()), "enabled": bool(passes)})
    mm.fit(X, y)
    folder = ROOT / models_dir
    prev_active = json.load(open(folder / "registry.json")).get("active") if (folder / "registry.json").exists() else None
    mm.save(folder)
    if not passes and prev_active:                     # keep the old active version
        reg = json.load(open(folder / "registry.json"))
        reg["active"] = prev_active
        json.dump(reg, open(folder / "registry.json", "w"), indent=1, default=str)
    out = {"version": mm.version, "wf_auc_5y": auc, "min_auc": min_auc, "previous_auc": cur_auc,
           "activated": bool(passes), "events": int(len(ev)), "live_trades": int((ev.w > 1).sum())}
    log.info("ml-train: %s", out)
    return out
