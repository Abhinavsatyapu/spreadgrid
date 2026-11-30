"""Live beta leaderboard: every ticker vs QQQ at 1 share : 1 share.

Per ticker: rolling beta, upside beta (QQQ up bars), downside beta (QQQ down bars), correlation,
beta stability (std of the beta over the last `hist` bars and a 95% OLS interval), dollar beta at
1:1 shares (beta * P / Q = $ the ticker is expected to move per $1 of QQQ move), and the expected
spread capture per 1% QQQ move of one pair:
    QQQ +1%: long 1 ticker / short 1 QQQ earns (beta_up * P - Q) * 1%
    QQQ -1%: short 1 ticker / long 1 QQQ earns (beta_dn * P - Q) * 1%
The anchored grid would pair QQQ with the best long name on an up-level and the best short name on a
down-level (corr >= 0.4, stable beta). O(m) per bar; fed by IncrementalBetas outputs."""
from __future__ import annotations

import math

import numpy as np

MIN_CORR = 0.4


class BetaBoard:
    def __init__(self, names: list[str], win: int, hist: int = 48):
        self.names, self.win, self.hist = list(names), win, hist
        self.m = len(names)
        self.buf = np.full((hist, self.m), np.nan)
        self.i = 0
        self.n = 0

    def update(self, out: dict) -> None:
        self.buf[self.i % self.hist] = out["beta"]
        self.i += 1
        self.n = min(self.n + 1, self.hist)
        self.out = out

    def rows(self, P: np.ndarray, q: float) -> list[dict]:
        o = getattr(self, "out", None)
        if o is None or not (q == q and q > 0):
            return []
        with np.errstate(invalid="ignore", divide="ignore"):
            sd = np.nanstd(self.buf[: self.n], 0) if self.n > 2 else np.full(self.m, np.nan)
        rows = []
        for j, t in enumerate(self.names):
            b, bu, bd, c, p = (float(o["beta"][j]), float(o["beta_up"][j]), float(o["beta_dn"][j]),
                               float(o["corr"][j]), float(P[j]))
            if not (b == b and p == p and p > 0):
                continue
            se = abs(b) * math.sqrt(max(0.0, 1 / (c * c) - 1) / max(1, self.win - 2)) if c == c and c != 0 else float("nan")
            stab = float(sd[j]) / abs(b) if b and sd[j] == sd[j] else float("nan")
            rows.append({"ticker": t, "px": p, "beta": b, "beta_up": _n(bu), "beta_dn": _n(bd), "corr": _n(c),
                         "beta_std": _n(float(sd[j])), "beta_ci95": [_n(b - 1.96 * se), _n(b + 1.96 * se)],
                         "stability": _n(stab),
                         "dollar_beta": b * p / q, "dollar_beta_up": _n(bu * p / q), "dollar_beta_dn": _n(bd * p / q),
                         "capture_long_per_1pct": _n((bu * p - q) * 0.01), "capture_short_per_1pct": _n((bd * p - q) * 0.01)})
        return rows

    def board(self, P: np.ndarray, q: float, top: int = 25) -> dict:
        rows = self.rows(P, q)
        stabs = [r["stability"] for r in rows if r["stability"] is not None]
        med = float(np.median(stabs)) if stabs else float("inf")
        ok = [r for r in rows if (r["corr"] or 0) >= MIN_CORR and (r["stability"] is None or r["stability"] <= med)]
        bl = max(ok, key=lambda r: r["capture_long_per_1pct"] or -1e9, default=None)
        bs = max(ok, key=lambda r: r["capture_short_per_1pct"] or -1e9, default=None)
        rows.sort(key=lambda r: -(r["capture_long_per_1pct"] or -1e9))
        return {"qqq": q, "window_bars": self.win, "stability_bars": self.n, "rule": {
                    "min_corr": MIN_CORR, "stability": "rolling std(beta)/|beta| <= cross-sectional median"},
                "best_long": bl and {k: bl[k] for k in ("ticker", "beta_up", "dollar_beta_up", "capture_long_per_1pct")},
                "best_short": bs and {k: bs[k] for k in ("ticker", "beta_dn", "dollar_beta_dn", "capture_short_per_1pct")},
                "rows": rows[:top], "n": len(rows)}


def _n(x):
    x = float(x)
    return None if x != x or x in (math.inf, -math.inf) else x


def board_from_bars(bars, names: list[str], win: int, hist: int = 48, top: int = 25) -> dict:
    """Offline board from a bar DataFrame of stock-equivalent closes (with a QQQ column)."""
    from .tickbars import IncrementalBetas
    names = [c for c in names if c in bars.columns]
    ib = IncrementalBetas(len(names), win, max(2, win // 4))
    bb = BetaBoard(names, win, hist)
    P = bars[names].ffill().to_numpy(float)
    Q = bars["QQQ"].ffill().to_numpy(float)
    for i in range(len(bars)):
        bb.update(ib.update(P[i], Q[i]))
    out = bb.board(P[-1], Q[-1], top)
    out["asof"] = str(bars.index[-1])
    return out
