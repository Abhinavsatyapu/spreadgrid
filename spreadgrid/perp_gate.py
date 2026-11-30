"""Per-ticker rolling gate for the perp engine, computed with the vectorised simulator (O(N) per
ticker instead of a full Engine replay): a ticker may open pairs only if its own rule P&L before
today has Sharpe >= gate over >= 3 years of trading."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from .vector import Costs, Rules, Sizing, rolling_spread, simulate


def live_rules(path=None) -> tuple[Rules, str]:
    f = Path(path) if path else Path(__file__).resolve().parents[1] / "config/live_rules.json"
    if f.exists():
        lr = json.load(open(f))
        r = {k: (float("nan") if v is None else v) for k, v in lr["rules"].items()}
        return Rules(**r), lr.get("sizing", "notional")
    return Rules(), "notional"


def compute_gate(px: pd.DataFrame, tickers: list[str], cfg=None, gate: float = 0.3, asof=None) -> dict:
    hedge = getattr(cfg, "hedge", "QQQ")
    rules, sz = live_rules()
    pnl = {}
    for t in tickers:
        if t not in px or px[t].notna().sum() < rules.lookback * 2 + 60:
            continue
        s = rolling_spread(px[t], px[hedge], rules.lookback)
        pnl[t] = simulate(s, rules, Sizing(sz, unit_notional=10_000), Costs.equities())["pnl"]
    P = pd.DataFrame(pnl).sort_index()
    asof = pd.Timestamp(asof or datetime.now(ZoneInfo("America/New_York")).date())
    hist = P.loc[:asof - pd.Timedelta(days=1)]
    sh, allowed, active = {}, [], {}
    for t in hist:
        x = hist[t].dropna()
        if x.std() > 0:
            sh[t] = float(x.mean() / x.std() * 252 ** .5)
            active[t] = int(x.ne(0).sum())                 # days in the market under these rules
            if active[t] > 252 * 3 and sh[t] >= gate:
                allowed.append(t)
    return {"asof": str(px.index[-1].date()), "tickers": list(tickers), "allowed": allowed,
            "trailing_sharpe": sh, "active_days": active,
            "min_sharpe": gate, "min_active_days": 252 * 3, "rules": rules.key()}
