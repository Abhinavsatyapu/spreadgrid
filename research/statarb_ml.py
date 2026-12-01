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
--retrain also adds the closed live paper trades (features recorded at the decision bar) to the FINAL fit:
  source   env STATARB_RO_DATABASE_URL (a SELECT-only Neon role) = the Render engine's journals in Postgres; without it
           the local state/statarb_*.db files. Books: live (statarb_paper) + hourly shadows A and B; C (30m bars) is counted
           but not used. Entries several books took at once are collapsed (live > A > B) and entries the research
           simulation already holds (same pair, side, bar +-2h) are dropped.
  weights  research 1.0, live book 3.0, shadow 1.5, scaled so live data never exceeds 25% of the total weight.
  honesty  the walk-forward above that decides shadow vs live uses the research sample ONLY: live rows never enter its
           training or its test folds. Live rows get their own forward test (each week of live trades is scored by a model
           trained only on data that exited >= 7 days before that week); if it has >= 30 trades and its AUC < 0.5 the model is
           kept in shadow mode."""
from __future__ import annotations

import json
import math
import multiprocessing as mp
import os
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
from spreadgrid import statarb_live_data as SD  # noqa: E402

EMBARGO = 35
W_BASE = {"live": 3.0, "A": 1.5, "B": 1.5}      # live book > shadow books > research (1.0)
LIVE_SHARE_CAP = 0.25                          # live rows never exceed 25% of the total training weight
FWD_EMBARGO_DAYS = 7                           # live forward test: train only on trades that exited this long before the week
FWD_MIN_N = 30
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
                         reason=int(r.reason), y=int(r.reason == 1), ts=str(D.idx[t]),
                         exit_ts=str(D.idx[min(int(r.exit), D.n - 1)]), **f))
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
    live, live_info = load_live(df) if retrain else (pd.DataFrame(), {"status": "not requested (no --retrain)"})
    print(f"{len(df)} research samples (+{len(live)} live), base target rate {df.y.mean():.3f} [{time.time() - t0:.0f}s]", flush=True)
    print("live data:", json.dumps(M._clean(live_info), default=str), flush=True)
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
    # live forward test (report + extra safety): live trades only ever score a model that never saw them
    name, use = best.rsplit("_", 1)
    fwd = live_forward(df, live, mk[name]) if len(live) else None
    res["live_forward"] = fwd
    if fwd and fwd.get("guard_checked") and fwd["auc"] < 0.5 and res["mode"] == "live":
        res["mode"] = "shadow"
        res["verdict"] += f" | demoted to SHADOW: live forward test AUC {fwd['auc']} < 0.5 on {fwd['n']} live trades"
    # final model on all samples (+ live closed trades on retrain), weighted, versioned
    full = pd.concat([df, live], ignore_index=True) if len(live) else df
    Xf = ML.matrix(full.to_dict("records"))
    w = np.concatenate([np.ones(len(df)), live_weights(live, len(df))]) if len(live) else None
    model = fit_weighted(mk[name](), Xf, full.y.to_numpy(), w)
    res["data"] = dict(research_rows=len(df), live_rows_used=len(live), live=live_info,
                       weights=dict(research=1.0, **W_BASE, live_share_cap=LIVE_SHARE_CAP,
                                    live_weight_total=round(float(w[len(df):].sum()), 3) if len(live) else 0.0))
    imp = importances(model, Xf, full.y.to_numpy())
    res["importances"] = imp
    version = save_model(model, dict(model=name, use=use, mode=res["mode"], threshold=round(float(full.y.mean()), 4),
                                     trained=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                     samples=len(full), live_samples=len(live), features=ML.FEATURES,
                                     data=res["data"], live_forward=fwd,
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


def fit_weighted(m, X, y, w=None):
    """fit with per-row weights (only the final estimator of a pipeline takes them)."""
    if w is None:
        return m.fit(X, y)
    from sklearn.pipeline import Pipeline
    if isinstance(m, Pipeline):
        return m.fit(X, y, **{f"{m.steps[-1][0]}__sample_weight": w})
    return m.fit(X, y, sample_weight=w)


def live_weights(live, n_research):
    """live book 3.0, shadows 1.5, then scaled down so live rows hold at most LIVE_SHARE_CAP of the total weight."""
    w = live.source.map(W_BASE).fillna(1.0).to_numpy(float)
    cap = LIVE_SHARE_CAP / (1 - LIVE_SHARE_CAP) * n_research
    return w * (cap / w.sum()) if w.sum() > cap else w


def load_live(df):
    """Closed live paper trades with entry-time features -> (DataFrame, info). Never raises: on any failure the retrain
    simply continues on the research sample and says so in info['status']."""
    info = {"status": "ok"}
    url = os.environ.get("STATARB_RO_DATABASE_URL", "")
    try:
        if url:
            ev = SD.read_postgres(url)
            info["source"] = "postgres (read-only role)"
        else:
            ev = {}
            for ns in SD.NS_SOURCE:
                f = ROOT / "state" / ("statarb_paper.db" if ns == "statarb_paper" else f"statarb_shadow_{ns[-1]}.db")
                if f.exists():
                    ev[ns] = SD.read_sqlite(str(f), ns)
            info["source"] = "local journals" if ev else "none"
        rows, books = SD.build(ev)
        info["books"] = books
    except Exception as e:  # noqa: BLE001  (type only: the message could carry connection details)
        info.update(status=f"unavailable ({type(e).__name__}); research sample only", source=info.get("source"))
        if url:
            print(f"::warning::live trades could not be read from Postgres ({type(e).__name__}); retrained on the research sample only")
        return pd.DataFrame(), info
    rs = [(r.pair, int(r.side), pd.Timestamp(r.ts)) for r in df.itertuples()] if "ts" in df else []
    rows, ndrop = SD.drop_research_overlap([dict(r, entry_ts=r["entry_ts"]) for r in rows], [(p, s, t.to_pydatetime()) for p, s, t in rs])
    info["dropped_as_already_in_research"] = ndrop
    info["rows_used"] = len(rows)
    info["by_source"] = {s: sum(1 for r in rows if r["source"] == s) for s in SD.TRAIN_SOURCES}
    return pd.DataFrame(rows), info


def live_forward(df, live, make):
    """Forward-in-time check on live trades: each calendar week of live entries is scored by a model fit only on rows that
    exited >= FWD_EMBARGO_DAYS before that week (research + earlier live), so a live trade never scores a model that saw it."""
    lv = live.copy()
    lv["_in"] = pd.to_datetime(lv.entry_ts, utc=True, format="ISO8601")
    lv["_out"] = pd.to_datetime(lv.exit_ts, utc=True, format="ISO8601")
    rs_out = pd.to_datetime(df.exit_ts, utc=True, format="ISO8601") if "exit_ts" in df else pd.Series(pd.NaT, index=df.index)
    wk = (lv._in - pd.to_timedelta(lv._in.dt.day_of_week, unit="D")).dt.normalize()
    P, keep = np.full(len(lv), np.nan), np.zeros(len(lv), bool)
    for w0 in sorted(wk.unique()):
        cut = pd.Timestamp(w0) - pd.Timedelta(days=FWD_EMBARGO_DAYS)
        tr_r = (rs_out < cut).to_numpy()
        tr_l = ((lv._out < cut) & (wk < w0)).to_numpy()
        tr = pd.concat([df[tr_r], lv[tr_l]], ignore_index=True)
        te = (wk == w0).to_numpy()
        if len(tr) < 150 or tr.y.nunique() < 2:
            continue
        wt = np.concatenate([np.ones(int(tr_r.sum())), live_weights(lv[tr_l], int(tr_r.sum()))]) if tr_l.any() else None
        m = fit_weighted(make(), ML.matrix(tr.to_dict("records")), tr.y.to_numpy(), wt)
        P[te] = m.predict_proba(ML.matrix(lv[te].to_dict("records")))[:, 1]
        keep[te] = True
        lv.loc[te, "_thr"] = float(tr.y.mean())
    out = dict(n=int(keep.sum()), n_live_trades=len(lv), embargo_days=FWD_EMBARGO_DAYS, min_n_for_guard=FWD_MIN_N)
    if not keep.any():
        return dict(out, note="no live week had enough earlier data to score", guard_checked=False)
    s = lv[keep].reset_index(drop=True)
    p = P[keep]
    y = s.y.to_numpy()
    take = p >= s._thr.to_numpy()
    out.update(hit_pct=round(100 * float(y.mean()), 1), mean_p=round(float(p.mean()), 3),
               take_pct=round(100 * float(take.mean()), 1), all_net=round(float(s.pnl.sum()), 2),
               taken_net=round(float(s.pnl[take].sum()), 2), skipped_net=round(float(s.pnl[~take].sum()), 2),
               taken_win_pct=round(100 * float((s.pnl[take] > 0).mean()), 1) if take.any() else None,
               all_win_pct=round(100 * float((s.pnl > 0).mean()), 1))
    from sklearn.metrics import roc_auc_score
    both = min(int(y.sum()), int((1 - y).sum())) >= 5
    out["auc"] = round(float(roc_auc_score(y, p)), 3) if both and len(np.unique(p)) > 1 else None
    out["guard_checked"] = bool(out["n"] >= FWD_MIN_N and out["auc"] is not None)
    return out


if __name__ == "__main__":
    main("--retrain" in sys.argv)
