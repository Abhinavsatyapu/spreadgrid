"""Rank the Hyperliquid xyz stock-perp universe by beta to QQQ (60m and daily, recent windows) and by
DOLLAR beta per share = beta x price / QQQ price. At 1 share ticker : 1 share QQQ the pair is only long
the beta gap when dollar beta per share > 1 (the ticker share moves more dollars than the QQQ share).
Liquidity from the public Hyperliquid info endpoint (24h notional volume, open interest), read-only.
Bonds / ETFs / indices are not candidates.

    python research/beta_rank.py -> results/beta_rank.csv, config/revert_selection.json
"""
from __future__ import annotations

import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
from grid_search import Panel  # noqa: E402

NOT_STOCKS = {"SMH", "MAGS", "IGV", "XBI", "XLE", "EWJ", "EWT", "EWY", "EWZ", "GDX", "URNM", "TLT", "IEF", "QQQ", "SPY",
              "SNXX", "BOT", "QNT", "STRC"}          # ETFs / indices / structured products
WIN = {"60m": 441, "daily": 126}                     # ~3 months of 60m bars, ~6 months of daily bars
RULE = dict(beta_60m=1.5, beta_daily=1.5, dollar_beta=1.0, corr_60m=0.4, day_volume_usd=1e6)


def liquidity(dexes=("xyz", "para")):
    out = {}
    for dex in dexes:
        req = urllib.request.Request("https://api.hyperliquid.xyz/info", data=json.dumps({"type": "metaAndAssetCtxs", "dex": dex}).encode(),
                                     headers={"Content-Type": "application/json"})
        m, c = json.load(urllib.request.urlopen(req, timeout=20))
        out.update({u["name"]: {"day_volume_usd": float(x.get("dayNtlVlm") or 0),
                                "oi_usd": float(x.get("openInterest") or 0) * float(x.get("markPx") or 0)}
                    for u, x in zip(m["universe"], c)})
    return out


def betas(D, win):
    R = np.log(D.S.astype(float)).diff().iloc[-win:]
    rq = np.log(D.q.astype(float)).diff().iloc[-win:]
    out = {}
    for c in D.cols:
        r = R[c]; ok = r.notna() & rq.notna()
        if ok.sum() < win // 2:
            continue
        b = float(np.cov(r[ok], rq[ok])[0, 1] / rq[ok].var())
        out[c] = (b, float(np.corrcoef(r[ok], rq[ok])[0, 1]), float(D.S[c].dropna().iloc[-1]))
    return out, float(D.q.iloc[-1])


def main():
    U = json.load(open(ROOT / "config/perp_universe.json"))
    liq = liquidity()
    b60, q60 = betas(Panel("60m"), WIN["60m"])
    bd, qd = betas(Panel("daily"), WIN["daily"])
    rows = []
    for t in sorted(set(b60) | set(bd)):
        if t in NOT_STOCKS:
            continue
        coin = U["map"].get(t, "")
        l = liq.get(coin, {})
        r = {"ticker": t, "coin": coin}
        if t in b60:
            r.update(beta_60m=b60[t][0], corr_60m=b60[t][1], price=b60[t][2], dollar_beta_60m=b60[t][0] * b60[t][2] / q60)
        if t in bd:
            r.update(beta_daily=bd[t][0], corr_daily=bd[t][1], dollar_beta_daily=bd[t][0] * bd[t][2] / qd)
            r.setdefault("price", bd[t][2])
        r.update(day_volume_usd=l.get("day_volume_usd", np.nan), oi_usd=l.get("oi_usd", np.nan))
        rows.append(r)
    df = pd.DataFrame(rows)
    df["dollar_beta_min"] = df[["dollar_beta_60m", "dollar_beta_daily"]].min(axis=1)
    df["high_beta"] = (df.beta_60m >= RULE["beta_60m"]) & (df.beta_daily >= RULE["beta_daily"])
    df["selected"] = df.high_beta & (df.dollar_beta_min > RULE["dollar_beta"]) & (df.corr_60m >= RULE["corr_60m"]) & \
        (df.day_volume_usd >= RULE["day_volume_usd"])
    df = df.sort_values(["selected", "beta_60m"], ascending=[False, False])
    df.to_csv(ROOT / "results/beta_rank.csv", index=False)
    sel = df[df.selected].ticker.tolist()
    json.dump({"asof": datetime.now(timezone.utc).isoformat(timespec="seconds"), "rule": RULE, "windows_bars": WIN,
               "qqq_now": q60, "selected": sel,
               "note": "default ticker set for mode 'revert' (paper research; not wired into the live engines)"},
              open(ROOT / "config/revert_selection.json", "w"), indent=1)
    return df, sel


if __name__ == "__main__":
    df, sel = main()
    pd.set_option("display.width", 250); pd.set_option("display.max_rows", 200)
    print(df.round(2).to_string(index=False))
    print("SELECTED", sel)
