"""Performance statistics."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


def stats(equity: pd.Series, bars_per_year: int, bench: pd.Series | None = None,
          capital: float | None = None) -> dict:
    eq = equity.dropna()
    if len(eq) < 3:
        return {}
    cap = capital or eq.iloc[0]
    rets = eq.diff().fillna(0) / cap           # returns on committed capital (no compounding)
    years = len(eq) / bars_per_year
    total = eq.iloc[-1] / cap - 1
    vol = rets.std() * math.sqrt(bars_per_year)
    sharpe = rets.mean() / rets.std() * math.sqrt(bars_per_year) if rets.std() > 0 else float("nan")
    dd = eq / eq.cummax() - 1
    out = {
        "total_return": total,
        "ann_return": total / years if years > 0 else float("nan"),
        "ann_vol": vol,
        "sharpe": sharpe,
        "max_drawdown": dd.min(),
        "worst_bar": rets.min(),
        "best_bar": rets.max(),
        "pct_bars_up": (rets > 0).mean(),
        "years": years,
    }
    if bench is not None:
        b = bench.reindex(eq.index).pct_change()
        df = pd.concat([rets, b], axis=1).dropna()
        if len(df) > 10 and df.iloc[:, 1].std() > 0:
            c = np.cov(df.iloc[:, 0], df.iloc[:, 1])
            out["beta_to_QQQ"] = c[0, 1] / c[1, 1]
            out["corr_to_QQQ"] = df.iloc[:, 0].corr(df.iloc[:, 1])
            down = df[df.iloc[:, 1] < 0]
            out["avg_ret_when_QQQ_down"] = down.iloc[:, 0].mean() if len(down) else float("nan")
    return out
