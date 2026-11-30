"""ML meta-labeling for stat-arb v2 (PAPER ONLY): does a model improve on the rules out of sample?

Samples: every rule signal of the selected v2 rule on the 41 v2 pairs (17 QQQ + 24 same-sector stock pairs),
per-pair simulation over all data (2024-01 .. now). Label = 1 if the trade exited at its z target
('target (z back)'), 0 if it hit the z stop / time stop / $ stop / end. Features: spreadgrid/statarb_ml.py.
Validation: purged + embargoed walk-forward on the quarterly OOS folds: a fold's model is trained only on
trades that EXITED more than EMBARGO bars before the fold starts; it is tested on trades ENTERED in the fold.
Models: logistic regression (standardised, baseline), sklearn HistGradientBoosting, LightGBM (if installed).
Uses: 'filter' = take the trade only if p >= the training base rate; 'size' = scale it by p / base rate in
[0.5, 1.5]. Compared with rules-only on the SAME OOS trades: net, max DD (trade-sequence, by exit time),
win %, Sharpe of daily P&L (by exit day), PSR, DSR (n_trials = models x uses).
Deployment rule: mode='live' only if the best model beats rules-only OOS on net AND Sharpe AND max DD on
the core-17 QQQ pairs that actually trade; otherwise mode='shadow'.
    python research/statarb_ml.py [--retrain]   -> models/statarb_meta/vN/, results/statarb_ml.json
--retrain also adds closed live paper trades from state/statarb_paper.db (features recorded at the signal)."""
from __future__ import annotations

import json
import math
import multiprocessing as mp
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import statarb_v2 as M  # noqa: E402
from edge_search import dsr_sr0, psr  # noqa: E402
from spreadgrid import statarb2 as S  # noqa: E402
from spreadgrid import statarb_ml as ML  # noqa: E402

EMBARGO = 35
_G = {}


def _pair_trades(p):
    D = M.D
    v = M.START_RULE
    A, B = D.leg(p[0]), D.leg(p[1])
    Q, TLT = D.leg("QQQ"), D.px["TLT"].astype(float).ffill().to_numpy()
    x, y = np.log(A), np.log(B)
    beta = S.BETA_FN[v["beta"]](x, y, S.BETA_W[v["beta"]])
    z = S.zscore(x, y, beta, v["L"])
    hl = S.rolling_half_life(x, y, beta)
    mode = "shares" if p[1] == "QQQ" else "dollar"
    qa, qb = S.shares_for(mode, A, B, beta, 1000.0)
    al = D.allow_bond & np.isfinite(A) & np.isfinite(B)
    _, _, _, T = S.simulate(A, B, z, al, S.tmax_from_hl(hl, v["tk"], v["L"]), qa, qb, D.ty, start=1,
                            z_in=v["z_in"], z_out=v["z_out"], z_stop=v["z_stop"], entry=v["entry"], usd_stop=150.0, **M.COST)
    ny = D.idx.tz_convert("America/New_York")
    rows = []
    for _, r in T.iterrows():
        t = int(r.entry) - 1                      # decision bar (fill is the next bar)
        if t < 950:
            continue
        f = ML.features_at(t, A, B, Q, TLT, beta, z, int(r.side), ny[t].hour, ny[t].weekday(), p[1] == "QQQ")
        rows.append(dict(pair=M.pid(p), core=p[1] == "QQQ", entry=int(r.entry), exit=int(r.exit), pnl=float(r.pnl),
                         reason=int(r.reason), y=int(r.reason == 1), **f))
    return rows


def models():
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    out = {"logit": lambda: make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(C=0.3, max_iter=2000)),
           "hgb": lambda: HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200, min_samples_leaf=40,
                                                         l2_regularization=1.0, random_state=0)}
    try:
        import lightgbm as lgb
        out["lgbm"] = lambda: lgb.LGBMClassifier(n_estimators=200, learning_rate=0.03, num_leaves=7, min_child_samples=40,
                                                 subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0,
                                                 random_state=0, verbose=-1)
    except Exception:  # noqa: BLE001
        pass
    return out


def seq_stats(df, w):
    """Trade-sequence stats for weights w (0 = skipped). P&L booked on the exit day."""
    D = M.D
    pnl = df.pnl.to_numpy() * w
    taken = w > 0
    n = int(taken.sum())
    day = D.day[df.exit.to_numpy()]
    d0 = D.day[D.oos0]
    daily = np.bincount(day - d0, weights=pnl, minlength=D.day[-1] - d0 + 1)
    order = np.argsort(df.exit.to_numpy(), kind="stable")
    eq = np.cumsum(pnl[order])
    dd = float((eq - np.maximum.accumulate(np.maximum(eq, 0))).min()) if len(eq) else 0.0
    sr = daily.mean() / daily.std() if daily.std() > 0 else 0.0
    return dict(trades=n, net=round(float(pnl.sum()), 2), max_dd=round(dd, 2),
                win_pct=round(100 * float((df.pnl.to_numpy()[taken] > 0).mean()), 1) if n else None,
                target_hit_pct=round(100 * float(df.y.to_numpy()[taken].mean()), 1) if n else None,
                sharpe=round(float(sr * math.sqrt(252)), 2), psr=round(psr(daily, 0.0), 3), _sr=float(sr), _daily=daily)


def main(retrain=False):
    t0 = time.time()
    M.D = D = M.Data()
    with mp.get_context("fork").Pool(7) as pool:
        rows = [r for rr in pool.map(_pair_trades, D.pairs) for r in rr]
    df = pd.DataFrame(rows).sort_values("entry").reset_index(drop=True)
    live = live_rows() if retrain else pd.DataFrame()
    print(f"{len(df)} research samples (+{len(live)} live), base target rate {df.y.mean():.3f} [{time.time() - t0:.0f}s]", flush=True)
    X = ML.matrix(df.to_dict("records"))
    mk = models()
    oos = {m: np.full(len(df), np.nan) for m in mk}
    base_rate = np.full(len(df), np.nan)
    for fi, (a, b) in enumerate(D.folds):
        tr = df.exit.to_numpy() < a - EMBARGO
        te = (df.entry.to_numpy() >= a) & (df.entry.to_numpy() < b)
        if tr.sum() < 150 or te.sum() == 0:
            continue
        base_rate[te] = df.y[tr].mean()
        for name, f in mk.items():
            m = f().fit(X[tr], df.y[tr])
            oos[name][te] = m.predict_proba(X[te])[:, 1]
    te_all = np.isfinite(base_rate)
    dfo = df[te_all].reset_index(drop=True)
    res = {"samples": len(df), "oos_samples": int(te_all.sum()), "embargo_bars": EMBARGO, "features": ML.FEATURES,
           "base_rate": round(float(df.y.mean()), 3), "results": {}}
    from sklearn.metrics import roc_auc_score
    trials = len(mk) * 2
    for scope in ("all41", "core17"):
        sel = np.ones(len(dfo), bool) if scope == "all41" else dfo.core.to_numpy()
        sub = dfo[sel].reset_index(drop=True)
        rules = seq_stats(sub, np.ones(len(sub)))
        rs = {"rules_only": rules}
        srs = [rules["_sr"]]
        for name in mk:
            p = oos[name][te_all][sel]
            br = base_rate[te_all][sel]
            auc = roc_auc_score(sub.y, p) if sub.y.nunique() > 1 else float("nan")
            rs[f"{name}_filter"] = dict(seq_stats(sub, (p >= br).astype(float)), auc=round(float(auc), 3))
            rs[f"{name}_size"] = dict(seq_stats(sub, np.clip(p / br, 0.5, 1.5)), auc=round(float(auc), 3))
            srs += [rs[f"{name}_filter"]["_sr"], rs[f"{name}_size"]["_sr"]]
        sr0 = dsr_sr0(srs, trials)
        for k, v in rs.items():
            v["dsr"] = round(psr(v.pop("_daily"), sr0), 3)
            v.pop("_sr")
        res["results"][scope] = rs
    core = res["results"]["core17"]
    best = max((k for k in core if k != "rules_only"), key=lambda k: (core[k]["sharpe"], core[k]["net"]))
    r0, rb = core["rules_only"], core[best]
    beats = rb["net"] > r0["net"] and rb["sharpe"] > r0["sharpe"] and rb["max_dd"] >= r0["max_dd"]
    res["best"] = best
    res["mode"] = "live" if beats else "shadow"
    res["verdict"] = (f"{best} beats rules-only out of sample on net, Sharpe and drawdown: the live engine uses it"
                      if beats else f"no model beats rules-only out of sample on net, Sharpe and drawdown together "
                                    f"(best: {best}); the model runs in SHADOW mode (logged, never gates orders)")
    # final model on all samples (+ live closed trades on retrain), versioned
    name, use = best.rsplit("_", 1)
    full = pd.concat([df, live], ignore_index=True) if len(live) else df
    Xf = ML.matrix(full.to_dict("records"))
    model = mk[name]().fit(Xf, full.y)
    imp = importances(model, Xf, full.y.to_numpy())
    res["importances"] = imp
    version = save_model(model, dict(model=name, use=use, mode=res["mode"], threshold=round(float(full.y.mean()), 4),
                                     trained=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                     samples=len(full), live_samples=len(live), features=ML.FEATURES,
                                     oos=res["results"], verdict=res["verdict"], importances=imp, embargo_bars=EMBARGO))
    res["version"] = version
    json.dump(M._clean(res), open(ROOT / "results/statarb_ml.json", "w"), indent=1)
    print(json.dumps(M._clean({k: res[k] for k in ("best", "mode", "verdict", "version")}), indent=1))
    for scope in res["results"]:
        for k, v in res["results"][scope].items():
            print(scope, k, {kk: v.get(kk) for kk in ("trades", "net", "max_dd", "win_pct", "target_hit_pct", "sharpe", "dsr", "auc")})
    print(f"done {time.time() - t0:.0f}s")


def importances(model, X, y):
    from sklearn.inspection import permutation_importance
    try:
        r = permutation_importance(model, X, y, n_repeats=5, random_state=0, scoring="roc_auc")
        v = r.importances_mean
    except Exception:  # noqa: BLE001
        v = np.zeros(len(ML.FEATURES))
    return sorted([dict(feature=f, importance=round(float(i), 4)) for f, i in zip(ML.FEATURES, v)], key=lambda d: -d["importance"])


def save_model(model, meta):
    import joblib
    ML.MODEL_DIR.mkdir(parents=True, exist_ok=True)
    vs = sorted(int(p.name[1:]) for p in ML.MODEL_DIR.glob("v*") if p.name[1:].isdigit())
    v = f"v{(vs[-1] + 1) if vs else 1}"
    d = ML.MODEL_DIR / v
    d.mkdir()
    joblib.dump(model, d / "model.joblib")
    meta["version"] = v
    json.dump(M._clean(meta), open(d / "meta.json", "w"), indent=1)
    json.dump({"version": v, "mode": meta["mode"], "updated": meta["trained"]}, open(ML.MODEL_DIR / "current.json", "w"), indent=1)
    return v


def live_rows():
    import sqlite3
    db = ROOT / "state/statarb_paper.db"
    if not db.exists():
        return pd.DataFrame()
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    ev = [json.loads(r[0]) for r in c.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"open\"%' OR data LIKE '{\"type\": \"close\"%' ORDER BY id")]
    opens, rows = {}, []
    for e in ev:
        if e["type"] == "open" and e.get("features"):
            opens[e["pair"]] = e
        elif e["type"] == "close" and e["pair"] in opens:
            o = opens.pop(e["pair"])
            rows.append(dict(pair=e["pair"], core=e["pair"].endswith("/QQQ"), entry=-1, exit=-1, pnl=e["pnl"],
                             reason=0, y=int(e["reason"] == "target (z back)"), **o["features"]))
    return pd.DataFrame(rows)


if __name__ == "__main__":
    main("--retrain" in sys.argv)
