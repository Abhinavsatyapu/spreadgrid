"""Cross-sectional, sector-hedged residual momentum across a semis/tech universe.

Implements the six improvements and tests them strictly:
  1. many stocks: rank ~45 names weekly, long the strongest, short the weakest
  2. sector hedge: residuals vs QQQ alone, or QQQ + SMH; the book is hedged with those ETFs
  3. earnings: post-earnings drift component (2-day abnormal reaction) and a pre-earnings blackout
  4. costs: weekly trading, per-side cost on every $ traded (mid-limit 2 bp .. taker 10 bp),
     ETF cost, short borrow, and a no-trade band
  5. risk sizing: inverse residual-vol weights, book scaled to a 10% annual vol target
  6. strict tests: 1-day execution lag, rolling walk-forward (params chosen on the past only),
     deflated Sharpe for the number of variants tried, block-bootstrap confidence interval

    python research/portfolio_study.py        -> results/portfolio_*.csv / .json
"""
from __future__ import annotations

import itertools
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "universe"
OUT = ROOT / "results"
START = "2004-01-01"          # SMH from 2000 + 1y betas + signal history
ETFS = ["QQQ", "SMH", "SPY", "IEF", "XLK", "SOXX"]
TARGET_VOL = 0.10
ETF_COST_BPS = 1.0
BORROW = 0.005


# --------------------------------------------------------------------------- data
def load():
    px = pd.read_csv(DATA / "close_1d.csv", index_col=0, parse_dates=True).loc["2000-01-01":]
    vol = pd.read_csv(DATA / "volume_1d.csv", index_col=0, parse_dates=True).reindex(px.index)
    px = px.dropna(how="all", axis=1)
    px = px[px["QQQ"].notna() & px["SMH"].notna()]
    ern = pd.read_csv(DATA / "earnings.csv", parse_dates=["date"])
    return px, vol.reindex(px.index), ern


def reaction_days(ern: pd.DataFrame, idx: pd.DatetimeIndex) -> dict[str, list[int]]:
    """Index of the first trading session that can react to each report (after-close -> next day)."""
    out = {}
    for t, g in ern.groupby("ticker"):
        pos = []
        for _, r in g.iterrows():
            d = pd.Timestamp(r["date"])
            i = idx.searchsorted(d)
            if i >= len(idx):
                continue
            if (r.get("hour") or 0) >= 12 and idx[i] == d:      # after the close
                i += 1
            if i < len(idx):
                pos.append(i)
        out[t] = sorted(set(pos))
    return out


# --------------------------------------------------------------------------- features
def features(px: pd.DataFrame, ern, hedge: list[str], beta_win=252):
    """Weekly betas, residual daily returns, signals. Everything at date t uses data <= t."""
    r = np.log(px).diff()
    stocks = [c for c in px.columns if c not in ETFS]
    F = r[hedge].values
    R = r[stocks].values
    idx = px.index
    fri = pd.Series(idx, index=idx).groupby(idx.to_period("W-FRI")).last().values
    reb = [idx.get_loc(d) for d in fri if d >= pd.Timestamp(START)]
    n, m, k = len(idx), len(stocks), len(hedge)
    betas = np.full((n, m, k), np.nan)
    for t in reb:
        lo = t - beta_win + 1
        if lo < 1:
            continue
        Fw = F[lo:t + 1]
        if np.isnan(Fw).any():
            continue
        X = np.column_stack([np.ones(len(Fw)), Fw])
        for j in range(m):
            y = R[lo:t + 1, j]
            ok = ~np.isnan(y)
            if ok.sum() < beta_win * 0.9:
                continue
            coef, *_ = np.linalg.lstsq(X[ok], y[ok], rcond=None)
            betas[t, j] = coef[1:]
    # carry weekly betas forward (residuals for day d use the last betas known before d)
    B = pd.DataFrame(betas.reshape(n, m * k)).ffill().shift(1).values.reshape(n, m, k)
    resid = R - np.einsum("nmk,nk->nm", np.nan_to_num(B), np.nan_to_num(F))
    resid[np.isnan(R) | np.isnan(B[:, :, 0])] = np.nan
    res = pd.DataFrame(resid, index=idx, columns=stocks)
    # earnings: 2-day abnormal reaction, standardised by trailing residual vol
    rd = reaction_days(ern, idx)
    rv = res.rolling(63, min_periods=40).std()
    car = pd.DataFrame(0.0, index=idx, columns=stocks)
    nxt = pd.DataFrame(np.inf, index=idx, columns=stocks)   # trading days until next report
    for s in stocks:
        days = rd.get(s, [])
        col = res[s].values
        for d in days:
            if d + 1 < n and np.isfinite(rv[s].values[d - 1] if d > 0 else np.nan):
                c = np.nansum(col[d:d + 2]) / (rv[s].values[d - 1] * math.sqrt(2))
                car.iloc[d + 2:d + 2 + 63, car.columns.get_loc(s)] = c      # usable from day d+2, ~1 quarter
        arr = np.full(n, np.inf)
        dd = np.array(days)
        if len(dd):
            pos = np.searchsorted(dd, np.arange(n), side="right")
            has = pos < len(dd)
            arr[has] = dd[pos[has]] - np.arange(n)[has]
        nxt[s] = arr
    return {"idx": idx, "reb": reb, "stocks": stocks, "res": res, "betas": B, "car": car, "next_ern": nxt,
            "r": r, "rv": rv}


def momentum(res: pd.DataFrame, L: int, skip: int = 5) -> pd.DataFrame:
    cum = res.rolling(L - skip, min_periods=int((L - skip) * .8)).sum().shift(skip)
    sd = res.rolling(L, min_periods=int(L * .8)).std()
    return cum / (sd * math.sqrt(L - skip))


def zcs(df: pd.DataFrame) -> pd.DataFrame:
    return df.sub(df.mean(axis=1), axis=0).div(df.std(axis=1).replace(0, np.nan), axis=0)


# --------------------------------------------------------------------------- backtest
def backtest(fe, px, vol, mom, hedge, q, pead, blackout, band, cost_bps):
    idx, reb, stocks = fe["idx"], fe["reb"], fe["stocks"]
    n, m = len(idx), len(stocks)
    sig = zcs(mom)
    if pead:
        sig = (sig + zcs(fe["car"].where(fe["car"] != 0))).fillna(sig) / 1.0
    sigv = sig.values
    rv = fe["rv"].values
    B = fe["betas"]
    pxv, volv = px[stocks].values, vol[stocks].values
    adv = (px[stocks] * vol[stocks]).rolling(20).median().values
    age = px[stocks].notna().cumsum().values
    nxt = fe["next_ern"].values
    W = np.zeros((n, m))
    H = np.zeros((n, len(hedge)))
    w_prev = np.zeros(m)
    for t in reb:
        elig = (age[t] > 300) & (pxv[t] > 5) & (adv[t] > 20e6) & np.isfinite(sigv[t]) & np.isfinite(rv[t]) \
            & np.isfinite(B[min(t + 1, n - 1), :, 0])
        if blackout:
            elig &= ~(nxt[t] <= 5)
        ids = np.where(elig)[0]
        w = np.zeros(m)
        if len(ids) >= 10:
            k = max(2, int(len(ids) * q))
            order = ids[np.argsort(sigv[t, ids])]
            lo, hi = order[:k], order[-k:]
            inv = 1 / rv[t]
            w[hi] = inv[hi] / inv[hi].sum()
            w[lo] = -inv[lo] / inv[lo].sum()
        if band:
            keep = (w_prev != 0) & (np.sign(w) == np.sign(w_prev)) & (np.abs(w - w_prev) < band * np.abs(w_prev))
            w[keep] = w_prev[keep]
        w_prev = w
        W[t] = w
        b = np.nan_to_num(B[min(t + 1, n - 1)])
        H[t] = -(w[:, None] * b).sum(axis=0)
    # forward-fill holdings between rebalances; execute at next close (1-day lag)
    is_reb = np.zeros(n, bool)
    is_reb[reb] = True
    Wd = pd.DataFrame(np.where(is_reb[:, None], W, np.nan)).ffill().fillna(0).values
    Hd = pd.DataFrame(np.where(is_reb[:, None], H, np.nan)).ffill().fillna(0).values
    Wh, Hh = np.roll(Wd, 2, axis=0), np.roll(Hd, 2, axis=0)
    Wh[:2] = Hh[:2] = 0
    R = np.nan_to_num(np.exp(fe["r"][stocks].values) - 1)
    RF = np.nan_to_num(np.exp(fe["r"][hedge].values) - 1)
    gross_raw = (Wh * R).sum(1) + (Hh * RF).sum(1)
    # vol target: scale factor fixed at each rebalance from trailing 63d raw returns (lagged)
    raw = pd.Series(gross_raw, index=idx)
    rvol = raw.rolling(63, min_periods=40).std().shift(2) * math.sqrt(252)
    scale = (TARGET_VOL / rvol).clip(0.25, 3.0)
    sc = pd.Series(np.where(is_reb, scale.values, np.nan), index=idx).ffill().shift(2).fillna(0).values
    turn_s = np.abs(np.diff(np.vstack([np.zeros(m), Wd * sc[:, None]]), axis=0)).sum(1)
    turn_e = np.abs(np.diff(np.vstack([np.zeros(len(hedge)), Hd * sc[:, None]]), axis=0)).sum(1)
    turn_s, turn_e = np.roll(turn_s, 1), np.roll(turn_e, 1)      # trades execute the day after
    short = (np.clip(-Wh, 0, None).sum(1) + np.clip(-Hh, 0, None).sum(1)) * sc
    ret = gross_raw * sc - turn_s * cost_bps / 1e4 - turn_e * ETF_COST_BPS / 1e4 - short * BORROW / 252
    s = pd.Series(ret, index=idx).loc[START:]
    return s, pd.Series(turn_s + turn_e, index=idx).loc[START:], pd.Series(sc, index=idx).loc[START:]


def perf(s: pd.Series, qqq: pd.Series | None = None) -> dict:
    s = s.dropna()
    if len(s) < 100 or s.std() == 0:
        return {"sharpe": 0.0}
    eq = (1 + s).cumprod()
    out = {"sharpe": s.mean() / s.std() * math.sqrt(252), "ann_ret": (eq.iloc[-1]) ** (252 / len(s)) - 1,
           "ann_vol": s.std() * math.sqrt(252), "max_dd": (eq / eq.cummax() - 1).min(),
           "hit_weeks": (s.groupby(s.index.to_period("W")).sum() > 0).mean()}
    if qqq is not None:
        q = qqq.reindex(s.index).fillna(0)
        out["beta_qqq"] = np.cov(s, q)[0, 1] / q.var()
        out["corr_qqq"] = s.corr(q)
    return out


def deflated_sharpe(best: pd.Series, all_sr_daily: np.ndarray) -> dict:
    """Bailey & Lopez de Prado (2014): probability the best SR is > 0 after N trials."""
    s = best.dropna()
    T = len(s)
    sr = s.mean() / s.std()
    N = len(all_sr_daily)
    g = 0.5772156649
    v = np.var(all_sr_daily, ddof=1)
    sr0 = math.sqrt(v) * ((1 - g) * norm.ppf(1 - 1 / N) + g * norm.ppf(1 - 1 / (N * math.e)))
    sk, ku = float(s.skew()), float(s.kurt()) + 3
    z = (sr - sr0) * math.sqrt(T - 1) / math.sqrt(1 - sk * sr + (ku - 1) / 4 * sr ** 2)
    return {"trials": N, "sr_ann": sr * math.sqrt(252), "sr0_ann": sr0 * math.sqrt(252), "dsr": float(norm.cdf(z))}


def block_bootstrap_sharpe(s: pd.Series, reps=2000, block=20, seed=1):
    x = s.dropna().values
    n = len(x)
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(reps):
        starts = rng.integers(0, n - block, n // block + 1)
        y = np.concatenate([x[a:a + block] for a in starts])[:n]
        out.append(y.mean() / y.std() * math.sqrt(252))
    return np.percentile(out, [5, 50, 95]).tolist()


# --------------------------------------------------------------------------- main
def main():
    t0 = time.time()
    px, vol, ern = load()
    qqq = np.exp(np.log(px["QQQ"]).diff()) - 1
    OUT.mkdir(exist_ok=True)
    fes = {}
    for hname, hedge in {"QQQ": ["QQQ"], "QQQ+SMH": ["QQQ", "SMH"]}.items():
        fes[hname] = features(px, ern, hedge)
        print("features", hname, f"{time.time() - t0:.0f}s", flush=True)
    moms = {(h, L): momentum(fes[h]["res"], L) for h in fes for L in (63, 126, 252)}

    grid = list(itertools.product(["QQQ", "QQQ+SMH"], [63, 126, 252], [0.2, 0.3], [0, 1], [0, 1], [0.0, 0.3]))
    rets, rows = {}, []
    for h, L, q, pead, blk, band in grid:
        name = f"{h}|L{L}|q{q}|pead{pead}|blk{blk}|band{band}"
        s, turn, sc = backtest(fes[h], px, vol, moms[(h, L)], fes[h] and (["QQQ"] if h == "QQQ" else ["QQQ", "SMH"]),
                               q, pead, blk, band, cost_bps=3.0)
        rets[name] = s
        p = perf(s, qqq)
        rows.append({"config": name, "hedge": h, "L": L, "q": q, "pead": pead, "blackout": blk, "band": band,
                     **p, "turnover_yr": float(turn.mean() * 252)})
    R = pd.DataFrame(rows).sort_values("sharpe", ascending=False)
    R.to_csv(OUT / "portfolio_grid.csv", index=False)
    print(R.head(12).round(3).to_string(index=False), flush=True)

    # ---- effect of each improvement (mean Sharpe across all other settings)
    effects = {f: R.groupby(f)["sharpe"].mean().round(3).to_dict() for f in ["hedge", "L", "q", "pead", "blackout", "band"]}

    # ---- rolling walk-forward: each year, pick the config with the best Sharpe on all prior years
    D = pd.DataFrame(rets)
    wf, picks = [], []
    for y in range(2009, D.index[-1].year + 1):
        hist = D.loc[:f"{y - 1}-12-31"]
        sr = hist.mean() / hist.std()
        best = sr.idxmax()
        seg = D.loc[f"{y}-01-01":f"{y}-12-31", best]
        wf.append(seg)
        picks.append({"year": y, "config": best, "year_ret": float((1 + seg).prod() - 1),
                      "year_sharpe": float(seg.mean() / seg.std() * math.sqrt(252)) if seg.std() > 0 else 0})
    WF = pd.concat(wf)
    wf_perf = perf(WF, qqq)
    boot = block_bootstrap_sharpe(WF)
    sr_daily = (D.mean() / D.std()).values
    best_name = R.iloc[0]["config"]
    dsr = deflated_sharpe(D[best_name], sr_daily)

    # ---- cost sensitivity for the walk-forward-most-picked config
    top = pd.Series([p["config"] for p in picks]).mode()[0]
    h, L, q, pe, bl, bd = top.split("|")
    hh = h
    costs = {}
    for c in (0, 2, 5, 10):
        s, _, _ = backtest(fes[hh], px, vol, moms[(hh, int(L[1:]))], ["QQQ"] if hh == "QQQ" else ["QQQ", "SMH"],
                           float(q[1:]), int(pe[-1]), int(bl[-1]), float(bd[4:]), cost_bps=c)
        costs[f"{c}bp"] = perf(s, qqq)
    # yearly table for the most-picked config + walk-forward
    s_top = D[top]
    yearly = pd.DataFrame({"walk_forward": WF.groupby(WF.index.year).apply(lambda x: (1 + x).prod() - 1),
                           "most_picked": s_top.groupby(s_top.index.year).apply(lambda x: (1 + x).prod() - 1),
                           "QQQ": qqq.loc[START:].groupby(qqq.loc[START:].index.year).apply(lambda x: (1 + x).prod() - 1)})
    eqc = pd.DataFrame({"walk_forward": (1 + WF).cumprod(), "most_picked": (1 + s_top.loc[WF.index[0]:]).cumprod(),
                        "QQQ": (1 + qqq.loc[WF.index[0]:]).cumprod()}).resample("W-FRI").last()
    summary = {"universe_size_now": int(len(fes["QQQ"]["stocks"])), "start": START, "end": str(D.index[-1].date()),
               "trials": len(grid), "best_in_sample": R.iloc[0].to_dict(), "effects_mean_sharpe": effects,
               "walk_forward": wf_perf, "walk_forward_bootstrap_sharpe_5_50_95": boot, "deflated_sharpe_best": dsr,
               "most_picked_config": top, "cost_sensitivity_most_picked": costs, "picks": picks,
               "yearly": json.loads(yearly.to_json()), "equity_weekly": json.loads(eqc.to_json(date_format="iso"))}
    json.dump(summary, open(OUT / "portfolio_study.json", "w"), indent=1, default=float)
    WF.to_csv(OUT / "portfolio_walkforward_daily.csv")
    print(json.dumps({k: summary[k] for k in ["walk_forward", "walk_forward_bootstrap_sharpe_5_50_95",
                                              "deflated_sharpe_best", "most_picked_config", "effects_mean_sharpe"]},
                     indent=1, default=float))
    print({k: round(v["sharpe"], 2) for k, v in costs.items()}, f"{time.time() - t0:.0f}s")


if __name__ == "__main__" and not (len(sys.argv) > 1 and sys.argv[1] == "book"):
    main()


def current_book(config: str, capital: float = 100_000) -> dict:
    """The book the strategy wants right now (latest weekly rebalance), for paper tracking."""
    px, vol, ern = load()
    h, L, q, pe, bl, bd = config.split("|")
    hedge = ["QQQ"] if h == "QQQ" else ["QQQ", "SMH"]
    fe = features(px, ern, hedge)
    mom = momentum(fe["res"], int(L[1:]))
    s, turn, sc = backtest(fe, px, vol, mom, hedge, float(q[1:]), int(pe[-1]), int(bl[-1]), float(bd[4:]), 3.0)
    t = fe["reb"][-1]
    sig = zcs(mom)
    if int(pe[-1]):
        sig = (sig + zcs(fe["car"].where(fe["car"] != 0))).fillna(sig)
    # rebuild the target weights at the last rebalance exactly as backtest() does
    idx, stocks = fe["idx"], fe["stocks"]
    rv, B = fe["rv"].values, fe["betas"]
    pxv = px[stocks].values
    adv = (px[stocks] * vol[stocks]).rolling(20).median().values
    age = px[stocks].notna().cumsum().values
    nxt = fe["next_ern"].values
    sv = sig.values
    elig = (age[t] > 300) & (pxv[t] > 5) & (adv[t] > 20e6) & np.isfinite(sv[t]) & np.isfinite(rv[t])
    if int(bl[-1]):
        elig &= ~(nxt[t] <= 5)
    ids = np.where(elig)[0]
    k = max(2, int(len(ids) * float(q[1:])))
    order = ids[np.argsort(sv[t, ids])]
    w = np.zeros(len(stocks))
    inv = 1 / rv[t]
    w[order[-k:]] = inv[order[-k:]] / inv[order[-k:]].sum()
    w[order[:k]] = -inv[order[:k]] / inv[order[:k]].sum()
    scale = float(pd.Series(sc).iloc[-1]) or 1.0
    b = np.nan_to_num(B[-1])
    legs = []
    for j in np.argsort(-sv[t]):
        if not elig[j]:
            continue
        legs.append({"ticker": stocks[j], "signal": float(sv[t, j]), "weight": float(w[j] * scale),
                     "notional": float(w[j] * scale * capital), "price": float(pxv[t, j]),
                     "shares": int(round(w[j] * scale * capital / pxv[t, j])) if w[j] else 0,
                     "resid_vol_ann": float(rv[t, j] * math.sqrt(252)),
                     "beta": [float(x) for x in b[j]], "days_to_earnings": None if not np.isfinite(nxt[t, j]) else int(nxt[t, j])})
    hedges = [{"ticker": e, "weight": float(-(w[:, None] * b).sum(0)[i] * scale),
               "notional": float(-(w[:, None] * b).sum(0)[i] * scale * capital)} for i, e in enumerate(hedge)]
    eq = (1 + s).cumprod()
    return {"config": config, "as_of": str(idx[t].date()), "scale": scale, "legs": legs, "hedges": hedges,
            "gross": float(np.abs(w).sum() * scale + sum(abs(x["weight"]) for x in hedges)),
            "last_52w_return": float(eq.iloc[-1] / eq.iloc[-253] - 1),
            "daily_returns_2y": {str(k.date()): float(v) for k, v in s.iloc[-504:].items()}}


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "book":
    cfg = json.load(open(OUT / "portfolio_study.json"))["most_picked_config"]
    json.dump(current_book(cfg), open(OUT / "portfolio_book.json", "w"), indent=1)
    print("book ->", OUT / "portfolio_book.json")
