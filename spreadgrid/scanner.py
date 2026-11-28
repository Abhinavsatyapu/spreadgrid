"""Universe scanner: beta scores + walk-forward eligibility for every ticker vs QQQ.

For each ticker it pulls history from the configured live provider (no static
files), then reports:

  BETA SCORE CARD
    beta_now        return beta to QQQ over the last `lookback` bars
    beta_median     median rolling beta over the whole history
    beta_stability  1 - (IQR of rolling beta / median)  (1 = rock steady, <0 = unstable)
    corr            return correlation to QQQ (hedge effectiveness)
    up_mult/dn_mult average ticker move / QQQ move on |QQQ| > 1-sigma bars
    same_dir        % of big QQQ bars where the ticker moved the same way
    half_life       mean-reversion half-life of the hedged spread (bars)
    ief_beta        ticker return beta to IEF (bond sensitivity)

  WALK-FORWARD (real Engine, both spread modes)
    first 60% of bars = in-sample, last 40% = out-of-sample, same parameters.
    A ticker/mode is ELIGIBLE only if IS Sharpe >= 0, OOS Sharpe >= min_oos_sharpe,
    and OOS max drawdown (of capital) better than max_oos_dd.

The engine refuses live trading for a ticker that is not eligible (override
with --force). Rules are re-learned from live data every time you scan.
"""
from __future__ import annotations

import copy
import logging
import math

import numpy as np
import pandas as pd

from .backtest import run_backtest
from .config import EngineConfig
from .feeds.base import INTERVAL_BARS_PER_YEAR

log = logging.getLogger("spreadgrid.scanner")


def beta_card(px: pd.DataFrame, t: str, hedge: str = "QQQ", bond: str = "IEF", L: int = 26) -> dict:
    r = np.log(px).diff()
    d = r[[t, hedge]].dropna()
    if len(d) < L + 5:
        return {"ticker": t, "bars": len(d), "error": "not enough history"}
    rb = (d[t].rolling(L).cov(d[hedge]) / d[hedge].rolling(L).var()).dropna()
    med = rb.median()
    iqr = rb.quantile(0.75) - rb.quantile(0.25)
    sig = d[hedge].std()
    up, dn = d[d[hedge] > sig], d[d[hedge] < -sig]
    lp = np.log(px[[t, hedge]].dropna())
    y, x = lp[t].iloc[-L:], lp[hedge].iloc[-L:]
    b = np.polyfit(x, y, 1)
    s = y - np.polyval(b, x)
    s0, ds = s.shift(1).dropna(), s.diff().dropna()
    phi = (s0 - s0.mean()).dot(ds) / ((s0 - s0.mean()) ** 2).sum()
    hl = -math.log(2) / math.log1p(phi) if -1 < phi < 0 else float("inf")
    out = {
        "ticker": t, "bars": len(d),
        "beta_now": rb.iloc[-1], "beta_median": med,
        "beta_stability": 1 - iqr / abs(med) if med else float("nan"),
        "corr": d[t].iloc[-L:].corr(d[hedge].iloc[-L:]),
        "up_mult": up[t].mean() / up[hedge].mean() if len(up) else float("nan"),
        "dn_mult": dn[t].mean() / dn[hedge].mean() if len(dn) else float("nan"),
        "same_dir": pd.concat([(up[t] > 0), (dn[t] < 0)]).mean() if len(up) + len(dn) else float("nan"),
        "half_life": hl,
    }
    if bond in px and px[bond].notna().sum() > L:
        db = r[[t, bond]].dropna().iloc[-L:]
        out["ief_beta"] = db[t].cov(db[bond]) / db[bond].var() if db[bond].var() > 0 else float("nan")
    return out


def walk_forward(cfg: EngineConfig, px: pd.DataFrame, split: float = 0.6) -> dict:
    need = [cfg.target, cfg.hedge, *cfg.extra_hedges]
    d = px.dropna(subset=need)
    warm = cfg.spread.lookback + (cfg.spread.zwin or cfg.spread.lookback) + 2
    if len(d) < warm + 30:
        return {"error": f"need >= {warm + 30} bars, have {len(d)}"}
    cut = d.index[int(len(d) * split)]
    # run once over everything so OOS starts warmed-up; then score each segment
    r = run_backtest(cfg, d)
    eq = r["history"]["equity"]
    cap = cfg.risk.capital
    bpy = cfg.costs.bars_per_year

    def seg(e):
        rets = e.diff().dropna() / cap
        if len(rets) < 5 or rets.std() == 0:
            return 0.0, 0.0, 0.0
        sh = rets.mean() / rets.std() * math.sqrt(bpy)
        dd = ((e - e.cummax()) / cap).min()
        return sh, rets.mean() * bpy, dd

    is_sh, is_ret, is_dd = seg(eq.loc[:cut])
    oos_sh, oos_ret, oos_dd = seg(eq.loc[cut:])
    h = r["history"].loc[cut:]
    return {"is_sharpe": is_sh, "is_ann": is_ret, "is_dd": is_dd, "oos_sharpe": oos_sh,
            "oos_ann": oos_ret, "oos_dd": oos_dd, "oos_in_mkt": (h["gross"] > 0).mean(),
            "oos_start": str(cut.date()), "fills": r["stats"].get("fills", 0)}


def scan(cfg: EngineConfig, px: pd.DataFrame, universe: list[str], interval: str,
         min_oos_sharpe: float = 0.3, max_oos_dd: float = -0.10) -> pd.DataFrame:
    rows = []
    bpy = INTERVAL_BARS_PER_YEAR.get(interval, 252)
    for t in universe:
        if t not in px or px[t].notna().sum() < 40:
            rows.append({"ticker": t, "error": "no data"})
            continue
        card = beta_card(px, t, cfg.hedge, cfg.bond, cfg.spread.lookback)
        best = None
        for mode in ("mean_reversion", "momentum"):
            c = copy.deepcopy(cfg)
            c.target, c.strategy, c.spread.mode = t, "spread_grid", mode
            c.costs.bars_per_year = bpy
            if mode == "momentum":
                c.spread.entry_z, c.spread.exit_z, c.spread.regime_rule = (1.0,), 0.5, "none"
                c.spread.lookback = max(c.spread.lookback, 52) if interval == "1wk" else c.spread.lookback
            c.risk.max_drawdown_pct, c.risk.max_daily_loss_pct = 1.0, 0.99   # research: no kill switch
            try:
                wf = walk_forward(c, px)
            except Exception as e:  # keep scanning other tickers
                log.exception("walk-forward failed for %s %s", t, mode)
                wf = {"error": str(e)}
            ok = ("error" not in wf and wf["is_sharpe"] >= 0 and wf["oos_sharpe"] >= min_oos_sharpe
                  and wf["oos_dd"] > max_oos_dd)
            card.update({f"{mode[:3]}_{k}": v for k, v in wf.items() if k not in ("oos_start",)})
            card[f"{mode[:3]}_eligible"] = ok
            if ok and (best is None or wf["oos_sharpe"] > card[f"{best[:3]}_oos_sharpe"]):
                best = mode
        card["recommended_mode"] = best or "NO TRADE"
        card["score"] = _score(card)
        rows.append(card)
    out = pd.DataFrame(rows)
    return out.sort_values("score", ascending=False, na_position="last") if "score" in out else out


def _score(c: dict) -> float:
    """0-100 composite. Weights hedge quality and OOS evidence, not in-sample fit."""
    def g(k, default=0.0):
        v = c.get(k, default)
        return default if v is None or (isinstance(v, float) and not math.isfinite(v)) else v
    oos = max(g("mea_oos_sharpe", -1), g("mom_oos_sharpe", -1))
    s = (30 * min(max(oos, 0), 1.5) / 1.5            # out-of-sample Sharpe (capped)
         + 25 * min(max(g("corr"), 0), 1)            # hedge effectiveness
         + 20 * min(max(g("beta_stability"), 0), 1)  # beta you can trust
         + 15 * (1 if g("half_life", 99) <= 6 else 0.5 if g("half_life", 99) <= 13 else 0)
         + 10 * min(max(g("same_dir"), 0), 1))
    return round(s, 1)
