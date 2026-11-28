"""Other textbook signals on the same universe/backtester + a foresight check of the plumbing.

    python research/signal_checks.py   -> results/signal_checks.csv
"""
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import portfolio_study as P  # noqa: E402

px, vol, ern = P.load()
qqq = np.exp(np.log(px.QQQ).diff()) - 1
fe = P.features(px, ern, ["QQQ", "SMH"])
res, idx, st = fe["res"], fe["idx"], fe["stocks"]
rows = []


def run(sig, name, q=0.2, cost=3.0):
    s, t, _ = P.backtest(fe, px, vol, sig, ["QQQ", "SMH"], q, 0, 0, 0.0, cost)
    p = P.perf(s, qqq)
    rows.append({"signal": name, "cost_bps": cost, "sharpe": p["sharpe"], "ann_ret": p["ann_ret"],
                 "max_dd": p["max_dd"], "sharpe_2004_14": P.perf(s.loc[:"2014"])["sharpe"],
                 "sharpe_2015_26": P.perf(s.loc["2015":])["sharpe"], "turnover_yr": float(t.mean() * 252)})
    print(rows[-1]["signal"], cost, round(p["sharpe"], 2), flush=True)


run(res.rolling(5).sum().shift(-7), "FORESIGHT check (uses next week; must be huge)")
for L in (5, 21):
    for c in (1.0, 3.0):
        run(-res.rolling(L).sum() / res.rolling(63).std(), f"residual reversal {L}d", cost=c)
run(P.momentum(res, 252, 21), "residual momentum 12-1")
run(np.log(px[st]).diff().rolling(252).sum().shift(21), "raw momentum 12-1 (hedged)")


def pead(kind, hold):
    S = pd.DataFrame(np.nan, index=idx, columns=st)
    for s in st:
        for _, r in ern[ern.ticker == s].iterrows():
            i = idx.searchsorted(pd.Timestamp(r.date))
            if i >= len(idx):
                continue
            if (r.hour or 0) >= 12 and idx[i] == pd.Timestamp(r.date):
                i += 1
            if i + 2 >= len(idx):
                continue
            if kind == "surprise":
                v = np.clip(r.surprise_pct, -50, 50) if np.isfinite(r.surprise_pct) else np.nan
            else:
                rv = fe["rv"][s].iloc[i - 1]
                v = res[s].iloc[i:i + 2].sum() / (rv * math.sqrt(2)) if rv > 0 else np.nan
            S.iloc[i + 2:i + 2 + hold, S.columns.get_loc(s)] = v
    return S


for kind in ("surprise", "car"):
    for hold in (20, 60):
        run(pead(kind, hold), f"earnings drift ({kind}, hold {hold}d)", q=0.5)
Path("results").mkdir(exist_ok=True)
pd.DataFrame(rows).to_csv(P.OUT / "signal_checks.csv", index=False)
