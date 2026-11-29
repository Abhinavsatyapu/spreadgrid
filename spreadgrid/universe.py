"""Every Hyperliquid perp that tracks a listed stock or equity ETF -> the engine's ticker universe.

    python -m spreadgrid universe        # discover + validate -> config/perp_universe.json

Steps
  1. list every live market on every perp dex (main + HIP-3: xyz, para, io, ...)
  2. drop non-equities (commodities, FX, rates, indices, crypto indices, pre-IPO/private names) and
     leveraged / inverse ETFs (they are not a stock-vs-index spread)
  3. map the coin to a Yahoo symbol (same name for US listings, overrides for foreign listings)
  4. VALIDATE the mapping: daily returns of the perp (Hyperliquid 1d candles) must correlate
     >= 0.5 with the Yahoo symbol's returns over the overlap; otherwise it is dropped (catches
     ticker collisions such as a perp named like an unrelated US ticker)
  5. tradeable = US-listed (closes at 16:00 ET like QQQ). Foreign listings are tracked on the
     dashboard but never traded: their daily close is hours away from QQQ's, which biases beta.
The scanner/gate then decides, every day, which tradeable tickers may actually open pairs.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("spreadgrid.universe")
ROOT = Path(__file__).resolve().parents[1]

NON_EQUITY = {
    # commodities / energy / metals
    "GOLD", "SILVER", "CL", "COPPER", "NATGAS", "PLATINUM", "PALLADIUM", "BRENTOIL", "ALUMINIUM", "CORN", "HO",
    "WHEAT", "SOY", "URANIUM",
    # FX, rates, indices, vol, crypto indices
    "JPY", "EUR", "GBP", "DXY", "KR200", "JP225", "SP500", "NIFTY", "XYZ100", "TOTAL2", "OTHERS", "BTCD",
    "BVIV", "10Y", "30Y", "2Y", "DRAM", "H100", "PURRDAT",
    # private / pre-IPO
    "ANT", "OAI", "ANTH", "SPCX", "CXMT", "UNITREE", "ZHIPU", "SHEIN", "OURA", "ANSEM", "MINIMAX",
}
LEVERAGED = {"SOXL", "SOXS", "TQQQ", "SQQQ", "MUU", "KORU", "NVDL", "TSLL", "MSTU"}
YAHOO = {   # Hyperliquid coin -> Yahoo symbol, where they differ
    "SKHX": "000660.KS", "SKHY": "000660.KS", "SMSN": "005930.KS", "SOFTBANK": "9984.T", "HYUNDAI": "005380.KS",
    "KIOXIA": "285A.T", "CAMBRICON": "688256.SS", "GIGADEV": "603986.SS", "TCNT": "0700.HK",
    "XIAOMI": "1810.HK", "RELIANCE": "RELIANCE.NS", "JIO": "JIOFIN.NS",
}


def hl_post(body, timeout=20):
    import urllib.request
    req = urllib.request.Request("https://api.hyperliquid.xyz/info", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def list_markets() -> dict[str, list[str]]:
    dexes = [d["name"] for d in hl_post({"type": "perpDexs"}) if d]
    out = {}
    for d in dexes:
        try:
            meta = hl_post({"type": "meta", "dex": d})
        except Exception as e:
            log.warning("dex %s: %s", d, e)
            continue
        live = [u["name"] for u in meta.get("universe", []) if not u.get("isDelisted")]
        if live:
            out[d] = live
    return out


def candidates(markets: dict) -> dict[str, dict]:
    """ticker -> {coin, yahoo, dex}. First dex listing wins (xyz is the deepest book)."""
    order = sorted(markets, key=lambda d: (d != "xyz", d))
    out = {}
    for d in order:
        for coin in markets[d]:
            base = coin.split(":")[-1]
            if base in NON_EQUITY or base in LEVERAGED or base in out:
                continue
            out[base] = {"coin": coin, "yahoo": YAHOO.get(base, base), "dex": d}
    return out


def perp_daily(coin: str, days: int = 120) -> pd.Series:
    end = int(time.time() * 1000)
    c = hl_post({"type": "candleSnapshot", "req": {"coin": coin, "interval": "1d",
                                                     "startTime": end - days * 86_400_000, "endTime": end}})
    return pd.Series({pd.Timestamp(x["t"], unit="ms").normalize(): float(x["c"]) for x in c})


def validate(cands: dict, min_corr: float = 0.5, sleep_s: float = 1.1) -> dict:
    import yfinance as yf
    syms = sorted({v["yahoo"] for v in cands.values()})
    yh = yf.download(syms, period="1y", interval="1d", auto_adjust=True, progress=False, threads=True)["Close"]
    out = {}
    for t, v in cands.items():
        y = yh[v["yahoo"]].dropna() if v["yahoo"] in yh else pd.Series(dtype=float)
        try:
            p = perp_daily(v["coin"])
        except Exception as e:
            log.warning("%s candles: %s", v["coin"], e)
            p = pd.Series(dtype=float)
        time.sleep(sleep_s)
        both = pd.concat([np.log(p).diff(), np.log(y).diff()], axis=1, keys=["p", "y"]).dropna()
        corr = float(both.p.corr(both.y)) if len(both) >= 15 else float("nan")
        foreign = "." in v["yahoo"]
        if foreign and len(both) >= 15:
            # Asian closes happen before the perp's UTC-midnight candle closes: allow a 1-day lead
            lag = pd.concat([np.log(p).diff(), np.log(y).diff().shift(1)], axis=1, keys=["p", "y"]).dropna()
            corr = max(corr, float(lag.p.corr(lag.y)) if len(lag) >= 15 else -1)
        rec = {**v, "corr": None if corr != corr else round(corr, 3), "n_overlap": int(len(both)),
               "yahoo_days": int(len(y)), "session": "foreign" if foreign else "us"}
        rec["valid"] = bool(corr == corr and corr >= min_corr and len(y) >= 20)
        rec["tradeable"] = rec["valid"] and not foreign
        out[t] = rec
        log.info("%-10s %-12s corr %s  %s", t, v["yahoo"], rec["corr"], "OK" if rec["valid"] else "dropped")
    return out


def build(path: Path = ROOT / "config/perp_universe.json", min_corr: float = 0.5) -> dict:
    mk = list_markets()
    cands = candidates(mk)
    val = validate(cands, min_corr)
    hedge = {"QQQ": "xyz:XYZ100"}
    keep = {t: v for t, v in val.items() if v["valid"]}
    doc = {"source": "Hyperliquid perpDexs/meta + Yahoo validation", "built": time.strftime("%Y-%m-%d"),
           "map": {**hedge, **{t: v["coin"] for t, v in sorted(keep.items())}},
           "yahoo": {t: v["yahoo"] for t, v in sorted(keep.items())},
           "tradeable": sorted(t for t, v in keep.items() if v["tradeable"]),
           "watch_only": sorted(t for t, v in keep.items() if not v["tradeable"]),
           "dropped": {t: {"coin": v["coin"], "yahoo": v["yahoo"], "corr": v["corr"]} for t, v in val.items() if not v["valid"]},
           "markets_seen": sum(len(v) for v in mk.values()), "dexes": sorted(mk)}
    json.dump(doc, open(path, "w"), indent=1)
    log.info("universe: %d mapped (%d tradeable, %d watch-only), %d dropped, from %d markets",
             len(keep), len(doc["tradeable"]), len(doc["watch_only"]), len(doc["dropped"]), doc["markets_seen"])
    return doc
