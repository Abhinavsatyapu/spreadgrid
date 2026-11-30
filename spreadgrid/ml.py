"""ML meta-labelling layer on top of the rule-based z-score strategy (Lopez de Prado, "Advances in
Financial Machine Learning", 2018, ch.3 meta-labelling + triple-barrier labels; ch.7 purged CV).

The RULES decide side and timing (momentum: z >= entry -> long stock / short QQQ). The model only
answers "is this particular entry worth taking?" (probability the trade hits its profit barrier
before its stop / time barrier). It never predicts prices and never opens a trade the rules didn't.

    features(sig, qqq, ief)        per-bar features, every value known at the close of that bar
    triple_barrier(sig, events)    labels + barrier end times (for purging)
    purged_walk_forward(...)       yearly expanding walk-forward, purge + embargo, out-of-sample probs
    MetaModel                      fit / predict / save / load with a versioned registry
    LiveGuard                      falls back to rules-only when the live model under-performs
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

FEATURES = ["z", "z_vel5", "z_vel20", "beta", "beta_stab", "half_life", "hurst", "adf", "spread_vol",
            "corr", "qqq_trend200", "qqq_ret20", "ief_ret20", "ief_trend200", "stock_vol20", "rel_ret20",
            "funding"]


def _on_own_days(x: pd.Series, fn) -> pd.Series:
    """Apply a rolling transform on the series' own valid days (holiday NaNs would poison it)."""
    v = x.dropna()
    return fn(v).reindex(x.index).ffill()


def features(sig: pd.DataFrame, qqq: pd.Series, ief: Optional[pd.Series] = None,
             funding: Optional[pd.Series] = None) -> pd.DataFrame:
    """sig = vector.add_diagnostics(vector.rolling_spread(...)). All inputs are at or before bar t."""
    f = pd.DataFrame(index=sig.index)
    f["z"] = sig.z
    f["z_vel5"] = sig.z - sig.z.shift(5)
    f["z_vel20"] = sig.z - sig.z.shift(20)
    f["beta"] = sig.beta
    f["beta_stab"] = (sig.beta / sig.beta.shift(63) - 1).clip(-3, 3)
    f["half_life"] = sig.get("half_life", np.nan).clip(upper=500) if "half_life" in sig else np.nan
    f["hurst"] = sig["hurst"] if "hurst" in sig else np.nan
    f["adf"] = sig["adf"] if "adf" in sig else np.nan
    f["spread_vol"] = sig.spread.diff().rolling(60).std()
    f["corr"] = sig["corr"]
    q = qqq.reindex(sig.index).ffill()
    f["qqq_trend200"] = _on_own_days(q, lambda x: x / x.rolling(200).mean() - 1)
    f["qqq_ret20"] = np.log(q).diff(20)
    if ief is not None:
        i = ief.reindex(sig.index).ffill()
        f["ief_ret20"] = np.log(i).diff(20)
        f["ief_trend200"] = _on_own_days(i, lambda x: x / x.rolling(200).mean() - 1)
    else:
        f["ief_ret20"] = f["ief_trend200"] = np.nan
    lr = np.log(sig.px).diff()
    f["stock_vol20"] = lr.rolling(20).std() * math.sqrt(252)
    f["rel_ret20"] = np.log(sig.px).diff(20) - np.log(sig.hpx).diff(20)
    f["funding"] = funding.reindex(sig.index).ffill() if funding is not None else 0.0
    return f[FEATURES]


def triple_barrier(sig: pd.DataFrame, entries: pd.DatetimeIndex, side: int = 1, horizon: int = 40,
                   mult: float = 1.5, vol_win: int = 60, cost: float = 0.002) -> pd.DataFrame:
    """For an entry decided at the close of t (filled at t+1), follow the pair's log-return
    side*(ln Pt - ln Ht) from t+1: +1 if it reaches +mult*vol*sqrt(horizon) first, 0 if it hits the
    lower barrier first or ends the horizon below `cost` (round-trip cost). `t1` = when the label
    became known (needed to purge overlapping training samples)."""
    lp, lh = np.log(sig.px.to_numpy()), np.log(sig.hpx.to_numpy())
    rel = side * (lp - lh)
    vol = pd.Series(np.diff(rel, prepend=np.nan), sig.index).rolling(vol_win).std().to_numpy()
    pos = sig.index.get_indexer(entries)
    rows = []
    n = len(sig)
    for t, i in zip(entries, pos):
        if i < 0 or i + 2 >= n or not (vol[i] == vol[i]) or vol[i] <= 0:
            continue
        b = mult * vol[i] * math.sqrt(horizon)
        start = i + 1
        end = min(start + horizon, n - 1)
        path = rel[start + 1:end + 1] - rel[start]
        up = np.nonzero(path >= b)[0]
        dn = np.nonzero(path <= -b)[0]
        ku = up[0] if len(up) else 10**9
        kd = dn[0] if len(dn) else 10**9
        if ku < kd:
            lab, k = 1, ku
        elif kd < ku:
            lab, k = 0, kd
        else:
            k = len(path) - 1
            lab = int(len(path) > 0 and path[-1] > cost)
        rows.append({"t": t, "t1": sig.index[start + 1 + k] if len(path) else sig.index[start],
                     "label": lab, "ret": float(path[k]) if len(path) else 0.0})
    return pd.DataFrame(rows).set_index("t") if rows else pd.DataFrame(columns=["t1", "label", "ret"])


# ---------------------------------------------------------------- models
def make_model(kind: str):
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression, SGDClassifier
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    if kind == "logit":
        return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                             LogisticRegression(C=0.5, max_iter=2000, class_weight="balanced"))
    if kind == "rf":
        return make_pipeline(SimpleImputer(strategy="median"),
                             RandomForestClassifier(n_estimators=300, max_depth=5, min_samples_leaf=50,
                                                    max_features="sqrt", class_weight="balanced_subsample",
                                                    n_jobs=-1, random_state=7))
    if kind == "lgbm":
        import lightgbm as lgb
        return lgb.LGBMClassifier(n_estimators=200, learning_rate=0.03, num_leaves=8, min_child_samples=60,
                                  subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=5.0,
                                  class_weight="balanced", random_state=7, verbose=-1)
    if kind == "sgd":            # online learner: partial_fit on each newly closed live trade
        return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                             SGDClassifier(loss="log_loss", alpha=1e-3, class_weight="balanced", random_state=7))
    raise ValueError(kind)


def purged_walk_forward(X: pd.DataFrame, y: pd.Series, t1: pd.Series, years, kind: str,
                        embargo_days: int = 20, min_train: int = 200) -> pd.Series:
    """Out-of-sample probabilities. For test year Y: train only on samples whose label was KNOWN
    before Y starts minus an embargo (t1 < Y - embargo), i.e. purged of every sample overlapping
    the test year; test on samples entered in Y."""
    p = pd.Series(np.nan, index=X.index)
    for Y in years:
        start = pd.Timestamp(f"{Y}-01-01")
        tr = t1 < start - pd.Timedelta(days=embargo_days)
        te = (X.index >= start) & (X.index < pd.Timestamp(f"{Y + 1}-01-01"))
        if tr.sum() < min_train or te.sum() == 0 or y[tr].nunique() < 2:
            continue
        m = make_model(kind)
        m.fit(X[tr], y[tr])
        p[te] = m.predict_proba(X[te])[:, 1]
    return p


def purged_kfold_score(X, y, t1, kind, k=5, embargo_days=20) -> float:
    """Purged k-fold with embargo (AFML 7.4): mean out-of-fold AUC."""
    from sklearn.metrics import roc_auc_score
    idx = np.arange(len(X))
    folds = np.array_split(idx, k)
    aucs = []
    for f in folds:
        t0, tN = X.index[f[0]], X.index[f[-1]]
        test = np.zeros(len(X), bool); test[f] = True
        train = ~test & ((t1 < t0) | (X.index > tN + pd.Timedelta(days=embargo_days))).to_numpy()
        if y[train].nunique() < 2 or y[test].nunique() < 2:
            continue
        m = make_model(kind).fit(X[train], y[train])
        aucs.append(roc_auc_score(y[test], m.predict_proba(X[test])[:, 1]))
    return float(np.mean(aucs)) if aucs else float("nan")


# ---------------------------------------------------------------- persisted, versioned model
@dataclass
class MetaModel:
    kind: str = "logit"
    threshold: float = 0.5
    version: str = ""
    trained_through: str = ""
    n_train: int = 0
    oos: dict = field(default_factory=dict)
    model: object = None

    def fit(self, X: pd.DataFrame, y: pd.Series) -> "MetaModel":
        self.model = make_model(self.kind).fit(X[FEATURES], y)
        self.n_train = int(len(X))
        self.trained_through = str(pd.Timestamp(X.index.max()).date()) if len(X) else ""
        h = hashlib.sha1(pd.util.hash_pandas_object(X[FEATURES].fillna(0)).values.tobytes()).hexdigest()[:8]
        self.version = f"{self.kind}-{self.trained_through}-{h}"
        return self

    def proba(self, row: dict | pd.DataFrame) -> float:
        X = row if isinstance(row, pd.DataFrame) else pd.DataFrame([{k: row.get(k, np.nan) for k in FEATURES}])
        return float(self.model.predict_proba(X[FEATURES])[:, 1][0])

    def take(self, row) -> tuple[bool, float]:
        p = self.proba(row)
        return p >= self.threshold, p

    def partial_update(self, X: pd.DataFrame, y: pd.Series) -> None:
        """Online update (only for kind='sgd')."""
        clf = self.model[-1] if hasattr(self.model, "__getitem__") else self.model
        if hasattr(clf, "partial_fit"):
            Xt = X[FEATURES]
            for step in list(self.model)[:-1]:
                Xt = step.transform(Xt)
            clf.partial_fit(Xt, y)

    def save(self, folder: str | Path) -> Path:
        import joblib
        folder = Path(folder); folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"meta_{self.version}.joblib"
        joblib.dump(self.model, path)
        reg_f = folder / "registry.json"
        reg = json.load(open(reg_f)) if reg_f.exists() else {"versions": []}
        meta = {k: v for k, v in asdict(self).items() if k != "model"}
        meta.update({"file": path.name, "saved": time.strftime("%Y-%m-%dT%H:%M:%S")})
        reg["versions"] = [v for v in reg["versions"] if v["version"] != self.version] + [meta]
        reg["active"] = self.version
        json.dump(reg, open(reg_f, "w"), indent=1, default=str)
        return path

    @staticmethod
    def load(folder: str | Path, version: str | None = None) -> Optional["MetaModel"]:
        import joblib
        folder = Path(folder)
        reg_f = folder / "registry.json"
        if not reg_f.exists():
            return None
        reg = json.load(open(reg_f))
        v = version or reg.get("active")
        meta = next((m for m in reg["versions"] if m["version"] == v), None)
        if not meta or not (folder / meta["file"]).exists():
            return None
        mm = MetaModel(**{k: meta[k] for k in ("kind", "threshold", "version", "trained_through", "n_train", "oos")})
        mm.model = joblib.load(folder / meta["file"])
        return mm


@dataclass
class LiveGuard:
    """Rules-only fallback. Every entry signal is recorded with the model's verdict; vetoed ones are
    tracked as shadow trades. After `min_n` closed decisions, the model is switched OFF if the trades
    it approved did worse than the ones it vetoed, or its precision fell below the rules' own hit
    rate minus `margin`. It is re-enabled only by a retrain that passes validation."""
    min_n: int = 20
    window: int = 60
    margin: float = 0.05
    enabled: bool = True
    reason: str = ""
    log: list = field(default_factory=list)       # [{"took": bool, "pnl": float}]

    def record(self, took: bool, pnl: float) -> None:
        self.log = (self.log + [{"took": bool(took), "pnl": float(pnl)}])[-self.window:]
        self._check()

    def _check(self) -> None:
        if len(self.log) < self.min_n or not self.enabled:
            return
        took = [x["pnl"] for x in self.log if x["took"]]
        veto = [x["pnl"] for x in self.log if not x["took"]]
        base = np.mean([x["pnl"] > 0 for x in self.log])
        prec = np.mean([p > 0 for p in took]) if took else 0.0
        if took and veto and np.mean(took) < np.mean(veto):
            self.enabled, self.reason = False, f"approved avg {np.mean(took):.2f} < vetoed avg {np.mean(veto):.2f}"
        elif took and prec < base - self.margin:
            self.enabled, self.reason = False, f"precision {prec:.2f} < base hit rate {base:.2f} - {self.margin}"

    def state(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_state(d: dict | None) -> "LiveGuard":
        return LiveGuard(**d) if d else LiveGuard()
