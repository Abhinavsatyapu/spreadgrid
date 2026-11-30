"""ML meta-labeling layer for stat-arb v2 (PAPER ONLY). The rules decide WHEN a trade is possible; the
model only estimates P(the signal reaches its z target before the z stop / time stop / $ stop) and can veto
or scale the entry. It runs live only if it beat rules-only out of sample (meta.json mode='live');
otherwise it runs in SHADOW mode: probabilities are logged next to every signal but never change an order.

Features at the decision bar t (bar close, data up to t only):
  z, |z|, dz3 (z_t - z_{t-3}), side, z_x_side, half-life (trailing 450), EG p and Hurst (trailing 900),
  beta, beta stability (std of beta over 35 bars), spread vol (std of spread changes, 35 bars),
  QQQ vol regime (35-bar vol / trailing-year median), QQQ trend (70-bar log return), QQQ-TLT corr (140),
  hour of day and weekday (New York), pair type (vs QQQ or stock-vs-stock), funding drag per day
  (constant-rate funding on the 1:1 / dollar legs, bp of gross), dollar imbalance of the legs.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from . import statarb2 as S

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = ROOT / "models/statarb_meta"
FEATURES = ["z", "abs_z", "dz3", "side", "z_x_side", "hl", "coint_p", "hurst", "beta", "beta_std", "spread_vol",
            "vol_regime", "qqq_trend", "bond_corr", "hour", "weekday", "vs_qqq", "funding_bp_day", "dollar_imb"]


def features_at(t: int, A, B, Q, TLT, beta, z, side: int, hour: int, weekday: int, vs_qqq: bool,
                fund_long=0.065, fund_short=0.03) -> dict:
    x, y = np.log(A[:t + 1]), np.log(B[:t + 1])
    f = {"z": z[t], "abs_z": abs(z[t]), "dz3": z[t] - z[t - 3] if t >= 3 else 0.0, "side": side,
         "z_x_side": z[t] * side, "beta": beta[t]}
    b = beta[t]
    w = x[-450:] - b * y[-450:]
    f["hl"] = min(S.half_life(w), 1000.0) if len(w) >= 100 else np.nan
    xs, ys = x[-900:], y[-900:]
    m = np.isfinite(xs) & np.isfinite(ys)
    eg = S.engle_granger(xs[m], ys[m]) if m.sum() > 200 else {"p": np.nan, "resid": np.array([])}
    f["coint_p"] = eg["p"]
    f["hurst"] = S.hurst(eg["resid"], 100) if len(eg["resid"]) else np.nan
    f["beta_std"] = float(np.nanstd(beta[max(0, t - 34):t + 1]))
    ds = np.diff(x[-36:] - b * y[-36:])
    f["spread_vol"] = float(np.nanstd(ds)) if len(ds) > 5 else np.nan
    lq = np.log(Q[:t + 1])
    rq = np.diff(lq[-1800:])
    v35 = np.nanstd(rq[-35:])
    vy = [np.nanstd(rq[i - 35:i]) for i in range(35, len(rq), 35)]
    f["vol_regime"] = float(v35 / np.nanmedian(vy)) if len(vy) > 3 and np.nanmedian(vy) > 0 else 1.0
    f["qqq_trend"] = float(lq[-1] - lq[-71]) if len(lq) > 71 else 0.0
    lt = np.log(TLT[:t + 1])
    a1, a2 = np.diff(lq[-141:]), np.diff(lt[-141:])
    mm = np.isfinite(a1) & np.isfinite(a2)
    f["bond_corr"] = float(np.corrcoef(a1[mm], a2[mm])[0, 1]) if mm.sum() > 70 else 0.0
    f["hour"], f["weekday"], f["vs_qqq"] = hour, weekday, int(vs_qqq)
    pa, pb = A[t], B[t]
    na, nb = (pa, pb) if vs_qqq else (500.0, 500.0)        # 1:1 shares vs QQQ, $500 + $500 stock pairs
    long_n, short_n = (na, nb) if side > 0 else (nb, na)
    f["funding_bp_day"] = (fund_long * long_n - fund_short * short_n) / 365 / (na + nb) * 1e4
    f["dollar_imb"] = (na - nb) / (na + nb) * side
    return {k: (float(v) if v is not None and np.isfinite(v) else np.nan) for k, v in f.items()}


def matrix(rows: list[dict]) -> np.ndarray:
    return np.array([[r.get(k, np.nan) for k in FEATURES] for r in rows], float)


class MetaModel:
    """Loaded model + its metadata (version, mode live|shadow, threshold, OOS metrics)."""

    def __init__(self, model, meta: dict):
        self.model, self.meta = model, meta

    @property
    def mode(self):
        return self.meta.get("mode", "shadow")

    def prob(self, feats: dict) -> float:
        X = matrix([feats])
        return float(self.model.predict_proba(X)[0, 1])

    def allow(self, p: float) -> bool:
        return p >= self.meta.get("threshold", 0.5)

    @staticmethod
    def load(dirpath: Path = MODEL_DIR):
        cur = dirpath / "current.json"
        if not cur.exists():
            return None
        try:
            import joblib
            c = json.load(open(cur))
            d = dirpath / c["version"]
            meta = json.load(open(d / "meta.json"))
            return MetaModel(joblib.load(d / "model.joblib"), meta)
        except Exception:  # noqa: BLE001
            return None


def sanitize(x):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else x
