"""Statistical-arbitrage study: QQQ vs high-beta tickers (Hyperliquid perps), PAPER ONLY.

1. Analysis per pair and dataset: return beta (OLS / EWMA / Kalman), return correlation, Engle-Granger
   cointegration of log prices (full sample, recent window, share of rolling windows cointegrated),
   OU half-life, Hurst exponent, dollar beta at 1:1 shares (beta x ticker price - QQQ price).
   Bonds: QQQ-TLT return correlation (analysis + optional entry filter only, TLT is never traded).
2. Rules (spreadgrid/statarb.py): z of s = log(T) - beta log(QQQ); enter at |z| >= z_in against the
   move, exit at |z| <= z_out, stop at |z| >= z_stop, time stop 3 x half-life; next-bar taker fills.
3. Walk-forward out-of-sample: for every pair and fold, the variant with the best in-sample Sharpe
   (>= 5 IS trades, all data before the fold) trades the unseen fold. Two families:
     filtered : the pair trades a fold only if, on the recent IS window, Engle-Granger p <= 0.10 and
                1 <= half-life <= HL_MAX bars;
     all      : no cointegration filter.
   Plus one "pooled" rule per dataset chosen once on pre-OOS data across all pairs (single shot).
4. Statistics: daily MTM P&L Sharpe, block-bootstrap CI, PSR, deflated Sharpe (lenient: variants of
   that pair x 2 families; strict: x all pairs x 4 datasets), max drawdown on the MTM equity curve.
   Edge bar: strict DSR >= 0.95, >= 30 OOS trades, >= 20 OOS days.
Sizing: 1 ticker share vs 1 QQQ share (user's rule); beta-neutral sizing as a labelled side comparison.

    python research/statarb_search.py [datasets...]  -> results/statarb*.json/csv, docs/statarb_report.md
"""
from __future__ import annotations

import itertools
import json
import math
import multiprocessing as mp
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))
from edge_search import boot_ci, dsr_sr0, psr  # noqa: E402
from grid_search import U, Panel  # noqa: E402
from spreadgrid.statarb import (BETA_FN, REASONS, SACosts, SAParams, engle_granger, half_life, hurst,  # noqa: E402
                                max_drawdown, signals, simulate, years)

CORE = ["MU", "AMD", "SNDK", "DELL", "LITE", "NVDA", "AVGO", "WDC", "CRWV", "STX"]
ETFS = {"SNXX", "SMH", "MAGS", "EWY", "EWT", "EWJ", "EWZ", "XBI", "XLE", "IGV", "GDX", "URNM"}   # SNXX = 2x SNDK ETF
NOT_TRADED = {"QQQ", "TLT", "IEF", "SPY"} | ETFS | set(U.get("watch_only", []))
DATASETS = ["60m", "daily", "5m", "1000T_long"]
CFG = {   # beta window W, z lookbacks L, IS eligibility window E, max half-life, bar hours
    "daily": dict(W=60, L=(10, 20, 40), E=252, HL_MAX=30, hours=24.0),
    "60m": dict(W=140, L=(35, 70, 140), E=450, HL_MAX=70, hours=1.0),
    "5m": dict(W=780, L=(78, 234, 390), E=1560, HL_MAX=390, hours=5 / 60),
    "1000T_long": dict(W=192, L=(48, 96, 192), E=756, HL_MAX=192, hours=24 * 52 / 2803),
}
Z_IN, Z_OUT, Z_STOP = (1.5, 2.0, 2.5), (0.0, 0.5), (3.0, 4.0)
BETAS, REGIME = ("ols", "kalman"), (False, True)
FAMILIES = ("filtered", "all")
COSTS = SACosts()
MIN_IS_TRADES = 5
TS_K = 3.0          # time stop = TS_K x half-life


def variants(name):
    L = CFG[name]["L"]
    return [dict(beta=b, L=l, z_in=zi, z_out=zo, z_stop=zs, regime=r)
            for b, l, zi, zo, zs, r in itertools.product(BETAS, L, Z_IN, Z_OUT, Z_STOP, REGIME)]


# --------------------------------------------------------------------------- pairs
def pick_pairs(max_extra=8):
    """Core user list + liquid high-beta extras: median trades per 15m candle on Hyperliquid >= 30,
    daily beta to QQQ over the last 252 days >= 1.3 and correlation >= 0.5."""
    cd = pd.read_csv(ROOT / "data/ticks/candles_15m.csv.gz", index_col=0)
    liq = {c[:-3]: float(v) for c, v in cd[[c for c in cd.columns if c.endswith("__n")]].median().items()}
    px = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True).iloc[-253:]
    r = np.log(px).diff().iloc[1:]
    rows = []
    for c in px.columns:
        if c in NOT_TRADED or c not in U["map"] or c == "QQQ" or r[c].notna().sum() < 200:
            continue
        m = r[[c, "QQQ"]].dropna()
        b = m[c].cov(m["QQQ"]) / m["QQQ"].var()
        rows.append(dict(t=c, coin=U["map"][c], beta_1d=round(float(b), 2),
                         corr_1d=round(float(m[c].corr(m["QQQ"])), 2), liq=liq.get(c, 0.0)))
    tab = pd.DataFrame(rows).set_index("t")
    extra = tab[(tab.liq >= 30) & (tab.beta_1d >= 1.3) & (tab.corr_1d >= 0.5) & ~tab.index.isin(CORE)]
    extra = extra.sort_values("beta_1d", ascending=False).head(max_extra)
    pairs = [c for c in CORE if c in tab.index] + list(extra.index)
    return pairs, tab.loc[[c for c in pairs]].reset_index().to_dict("records")


# --------------------------------------------------------------------------- data context
class Ctx:
    def __init__(self, name, pairs):
        D = Panel(name)
        self.D, self.name, self.cfg = D, name, CFG[name]
        self.pairs = [p for p in pairs if p in D.S.columns and D.S[p].notna().sum() > 3 * self.cfg["W"]]
        self.idx, self.n = D.idx, D.n
        self.Q = D.q.to_numpy(float)
        self.ty = years(D.idx)
        self.ann = D.ann
        loc = D.idx.tz_convert("UTC").tz_localize(None) if D.idx.tz is not None else D.idx
        self.day = pd.factorize(loc.normalize())[0]
        self.ndays = self.day.max() + 1
        self.folds = [(int(D.idx.searchsorted(a)), int(D.idx.searchsorted(b))) for a, b in D.folds]
        self.folds = [(a, b) for a, b in self.folds if b - a > 5]
        self.oos0 = self.folds[0][0]
        lq, lb = np.log(D.q), np.log(D.bond)
        rq, rb = lq.diff(), lb.diff()
        self.bond_corr = rq.rolling(self.cfg["W"], min_periods=self.cfg["W"] // 2).corr(rb).to_numpy()
        self.allow_reg = np.nan_to_num(self.bond_corr, nan=0.0) < 0
        self.bond_corr_full = float(rq.corr(rb))

    def series(self, t):
        s = self.D.S[t].ffill(limit=3)
        return s

    def daily(self, pnl, a=0, b=None):
        b = self.n if b is None else b
        d = np.bincount(self.day[a:b] - self.day[a], weights=pnl[a:b], minlength=self.day[b - 1] - self.day[a] + 1)
        has = np.bincount(self.day[a:b] - self.day[a], minlength=len(d)) > 0
        return d[has]


def sharpe(d, ann):
    d = d[np.isfinite(d)]
    return float(d.mean() / d.std() * math.sqrt(ann)) if len(d) > 2 and d.std() > 0 else 0.0


# --------------------------------------------------------------------------- analysis
def analyse(X: Ctx, t):
    cfg, W = X.cfg, X.cfg["W"]
    P = X.series(t)
    m = P.notna().to_numpy() & np.isfinite(X.Q)
    x, y = np.log(P.to_numpy(float)), np.log(X.Q)
    rx, ry = np.diff(x[m]), np.diff(y[m])
    beta_full = float(np.cov(rx, ry)[0, 1] / np.var(ry, ddof=1))
    corr = float(np.corrcoef(rx, ry)[0, 1])
    b_ols, b_ew, b_kf = (BETA_FN[k](x, y, W) for k in ("ols", "ewma", "kalman"))
    eg = engle_granger(x[m], y[m])
    E = cfg["E"]
    xm, ym = x[m], y[m]
    egr = engle_granger(xm[-E:], ym[-E:])
    hl = half_life(egr["resid"])
    hu = hurst(egr["resid"], max_lag=min(100, E // 5))
    # rolling windows cointegrated
    ps = [engle_granger(xm[i:i + E], ym[i:i + E])["p"] for i in range(0, len(xm) - E + 1, max(1, E // 4))]
    last = lambda a: float(a[np.isfinite(a)][-1]) if np.isfinite(a).any() else float("nan")  # noqa: E731
    bl = last(b_ols)
    px_t, px_q = float(P.dropna().iloc[-1]), float(X.Q[-1])
    rb = pd.Series(b_ols).dropna()
    return dict(
        pair=f"QQQ vs {t}", ticker=t, coin=U["map"].get(t), bars=int(m.sum()),
        beta_full=round(beta_full, 2), beta_ols_now=round(bl, 2), beta_ewma_now=round(last(b_ew), 2),
        beta_kalman_now=round(last(b_kf), 2), beta_roll_std=round(float(rb.std()), 2) if len(rb) else None,
        corr=round(corr, 2), coint_p_full=round(eg["p"], 3), coint_p_recent=round(egr["p"], 3),
        pct_windows_coint_5pct=round(100 * float(np.mean(np.array(ps) < 0.05)), 1) if ps else None,
        half_life_bars=round(hl, 1) if np.isfinite(hl) else None,
        half_life_hours=round(hl * cfg["hours"], 1) if np.isfinite(hl) else None,
        hurst=round(hu, 2), price=round(px_t, 2), qqq=round(px_q, 2),
        dollar_beta_gap=round(bl * px_t - px_q, 2),
        beta_capture_1to1=bool(bl * px_t > px_q),
    )


# --------------------------------------------------------------------------- walk-forward
_G: dict = {}


def eligibility(X, x, y, a):
    E = X.cfg["E"]
    lo = max(0, a - E)
    xs, ys = x[lo:a], y[lo:a]
    m = np.isfinite(xs) & np.isfinite(ys)
    if m.sum() < E // 2:
        return False, float("nan"), float("nan")
    eg = engle_granger(xs[m], ys[m])
    hl = half_life(eg["resid"])
    ok = eg["p"] <= 0.10 and 1 <= hl <= X.cfg["HL_MAX"]
    return bool(ok), float(eg["p"]), float(hl)


def tmax_from(hl, L):
    if not np.isfinite(hl) or hl <= 0:
        return int(2 * L)
    return int(min(max(round(TS_K * hl), 3), 4 * L))


def _pair_job(t):
    X: Ctx = _G["X"]
    sizing = _G["sizing"]
    P = X.series(t).to_numpy(float)
    x, y = np.log(P), np.log(X.Q)
    V = variants(X.name)
    sig = {}
    for b in BETAS:
        for L in X.cfg["L"]:
            sig[(b, L)] = signals(pd.Series(P), pd.Series(X.Q), b, X.cfg["W"], L)
    Pf = pd.Series(P).ffill().to_numpy()
    valid = np.isfinite(P)

    def run(v, a, b, tmax):
        beta, z = sig[(v["beta"], v["L"])]
        allow = valid & (X.allow_reg if v["regime"] else True)
        p = SAParams(beta=v["beta"], W=X.cfg["W"], L=v["L"], z_in=v["z_in"], z_out=v["z_out"], z_stop=v["z_stop"],
                     t_max=tmax, regime=v["regime"], sizing=sizing)
        return simulate(Pf, X.Q, z, beta, allow, X.ty, p, COSTS, start=a, end=b)

    out = {"ticker": t, "folds": [], "fixed_sr": [], "fixed": [],
           "a0": int(max(X.oos0, np.argmax(valid)))}
    oos = {f: dict(pnl=np.zeros(X.n), ps=np.zeros(X.n), pq=np.zeros(X.n), trades=[]) for f in FAMILIES}
    for a, b in X.folds:
        ok, pv, hl = eligibility(X, x, y, a)
        best, bsr = None, -np.inf
        for i, v in enumerate(V):
            tm = tmax_from(hl, v["L"])
            pnl, _, _, T = run(v, 0, a, tm)
            if len(T) < MIN_IS_TRADES:
                continue
            s = sharpe(X.daily(pnl, 0, a), X.ann)
            if s > bsr:
                best, bsr = i, s
        rec = dict(start=str(X.idx[a]), end=str(X.idx[min(b, X.n) - 1]), eligible=ok, coint_p=round(pv, 3),
                   half_life=round(hl, 1) if np.isfinite(hl) else None, chosen=best, is_sharpe=round(bsr, 2))
        out["folds"].append(rec)
        if best is None:
            continue
        v = V[best]
        pnl, ps, pq, T = run(v, a, b, tmax_from(hl, v["L"]))
        for f in FAMILIES:
            if f == "filtered" and not ok:
                continue
            oos[f]["pnl"][a:b] += pnl[a:b]
            oos[f]["ps"][a:b] += ps[a:b]
            oos[f]["pq"][a:b] += pq[a:b]
            oos[f]["trades"].append(T.assign(variant=best))
    # fixed variants over the whole OOS span (DSR variance + pooled rule selection)
    _, _, hl0 = eligibility(X, x, y, X.oos0)
    for i, v in enumerate(V):
        tm = tmax_from(hl0, v["L"])
        pnl_is, _, _, Tis = run(v, 0, X.oos0, tm)
        pnl, ps, pq, T = run(v, X.oos0, X.n, tm)
        d = X.daily(pnl, X.oos0)
        out["fixed_sr"].append(float(d.mean() / d.std()) if d.std() > 0 else 0.0)
        out["fixed"].append(dict(is_daily=X.daily(pnl_is, 0, X.oos0), is_trades=len(Tis), oos_pnl=pnl, oos_ps=ps,
                                 oos_pq=pq, oos_trades=T))
    for f in FAMILIES:
        tr = oos[f]["trades"]
        oos[f]["trades"] = pd.concat(tr, ignore_index=True) if tr else pd.DataFrame()
    out["oos"] = oos
    return out


def trade_stats(X: Ctx, pnl, ps, pq, T: pd.DataFrame, a, n_trials, sr_pool):
    d = X.daily(pnl, a)
    active_days = int(len(d))
    n = len(T)
    res = dict(trades=n, oos_days=active_days)
    if n:
        w, l = T.pnl[T.pnl > 0], T.pnl[T.pnl <= 0]
        res.update(win_pct=round(100 * len(w) / n, 1),
                   pf=round(float(w.sum() / -l.sum()), 2) if l.sum() < 0 else None,
                   avg_win=round(float(w.mean()), 2) if len(w) else 0.0,
                   avg_loss=round(float(l.mean()), 2) if len(l) else 0.0,
                   avg_trade=round(float(T.pnl.mean()), 2),
                   hold_bars=round(float(T.bars.mean()), 1),
                   hold_hours=round(float(T.bars.mean()) * X.cfg["hours"], 1),
                   long_spread=int((T.side > 0).sum()), short_spread=int((T.side < 0).sum()),
                   exits={REASONS[int(k)]: int(v) for k, v in T.reason.value_counts().items()})
    sr = sharpe(d, X.ann)
    sr0 = dsr_sr0(sr_pool, n_trials) if len(sr_pool) > 1 else 0.0
    res.update(net=round(float(pnl.sum()), 2), stock_leg=round(float(ps.sum()), 2), qqq_leg=round(float(pq.sum()), 2),
               max_dd=round(max_drawdown(pnl[a:]), 2), sharpe=sr,
               sharpe_ci=[round(v, 2) for v in boot_ci(d, X.ann, block=5)] if len(d) > 10 else [None, None],
               psr=psr(d, 0.0) if len(d) > 10 else float("nan"),
               dsr=psr(d, sr0) if len(d) > 10 else float("nan"), n_trials=n_trials)
    res["sharpe"] = round(res["sharpe"], 2)
    for k in ("psr", "dsr"):
        res[k] = round(res[k], 3) if np.isfinite(res[k]) else None
    res["edge"] = bool(res["dsr"] is not None and res["dsr"] >= 0.95 and n >= 30 and active_days >= 20)
    return res


def pooled_sensitivity(X: Ctx, v, sizing, all_sr, n_trials):
    """Pooled rule re-run over the OOS span: fill on the signal bar's close (delay 0) and zero costs."""
    res = {}
    for label, delay, costs in (("fill_same_bar", 0, COSTS), ("zero_costs", 1, SACosts(0, 0, 0, 0)),
                                ("zero_costs_same_bar", 0, SACosts(0, 0, 0, 0))):
        pnl, ps, pq, Ts = np.zeros(X.n), np.zeros(X.n), np.zeros(X.n), []
        for t in X.pairs:
            P = X.series(t).to_numpy(float)
            x, y = np.log(P), np.log(X.Q)
            _, _, hl = eligibility(X, x, y, X.oos0)
            beta, z = signals(pd.Series(P), pd.Series(X.Q), v["beta"], X.cfg["W"], v["L"])
            allow = np.isfinite(P) & (X.allow_reg if v["regime"] else True)
            p = SAParams(beta=v["beta"], W=X.cfg["W"], L=v["L"], z_in=v["z_in"], z_out=v["z_out"], z_stop=v["z_stop"],
                         t_max=tmax_from(hl, v["L"]), regime=v["regime"], sizing=sizing, delay=delay)
            a, b_, c, T = simulate(pd.Series(P).ffill().to_numpy(), X.Q, z, beta, allow, X.ty, p, costs, start=X.oos0)
            pnl += a; ps += b_; pq += c; Ts.append(T)
        st = trade_stats(X, pnl, ps, pq, pd.concat(Ts, ignore_index=True), X.oos0, n_trials, all_sr)
        res[label] = {k: st.get(k) for k in ("trades", "win_pct", "pf", "net", "stock_leg", "qqq_leg", "max_dd", "sharpe", "dsr")}
    return res


def run_dataset(name, pairs, sizing="shares", procs=4):
    t0 = time.time()
    X = Ctx(name, pairs)
    _G.update(X=X, sizing=sizing)
    with mp.get_context("fork").Pool(min(procs, len(X.pairs))) as pool:
        outs = pool.map(_pair_job, X.pairs)
    V = variants(name)
    nV = len(V)
    analysis = [analyse(X, t) for t in X.pairs] if sizing == "shares" else []
    lenient_trials = nV * len(FAMILIES)
    strict_trials = nV * len(FAMILIES) * len(X.pairs) * len(DATASETS)
    all_sr = [s for o in outs for s in o["fixed_sr"]]
    per_pair = {f: [] for f in FAMILIES}
    port = {f: dict(pnl=np.zeros(X.n), ps=np.zeros(X.n), pq=np.zeros(X.n), T=[]) for f in FAMILIES}
    chosen = {f: [] for f in FAMILIES}
    for o in outs:
        for f in FAMILIES:
            O = o["oos"][f]
            T = O["trades"]
            st = trade_stats(X, O["pnl"], O["ps"], O["pq"], T, o["a0"], strict_trials, all_sr)
            st_l = trade_stats(X, O["pnl"], O["ps"], O["pq"], T, o["a0"], lenient_trials, o["fixed_sr"])
            st["dsr_lenient"] = st_l["dsr"]
            st["folds_traded"] = sum(1 for r in o["folds"] if r["chosen"] is not None and (f == "all" or r["eligible"]))
            st["folds"] = len(o["folds"])
            per_pair[f].append(dict(pair=f"QQQ vs {o['ticker']}", ticker=o["ticker"], **st))
            port[f]["pnl"] += O["pnl"]; port[f]["ps"] += O["ps"]; port[f]["pq"] += O["pq"]
            if len(T):
                port[f]["T"].append(T.assign(ticker=o["ticker"]))
                chosen[f] += [V[int(i)] for i in T.drop_duplicates("variant").variant] if "variant" in T else []
    portfolio = {}
    for f in FAMILIES:
        T = pd.concat(port[f]["T"], ignore_index=True) if port[f]["T"] else pd.DataFrame(columns=["pnl", "bars", "side", "reason"])
        portfolio[f] = trade_stats(X, port[f]["pnl"], port[f]["ps"], port[f]["pq"], T, X.oos0, strict_trials, all_sr)
        portfolio[f]["equity"] = np.cumsum(port[f]["pnl"][X.oos0:]).round(2)[:: max(1, (X.n - X.oos0) // 400)].tolist()
        if f == "all" and sizing == "shares" and len(T):
            _G.setdefault("trades_out", {})[name] = T
    # pooled rule: one variant chosen on pre-OOS data across all pairs (sum of IS daily Sharpe), then OOS
    score = []
    n_is = sum(1 for o in outs if max(f["is_trades"] for f in o["fixed"]) >= MIN_IS_TRADES)   # pairs with IS history
    for i in range(nV):
        srs = [sharpe(o["fixed"][i]["is_daily"], X.ann) for o in outs if o["fixed"][i]["is_trades"] >= MIN_IS_TRADES]
        score.append(np.mean(srs) if len(srs) >= max(1, n_is // 2) else -np.inf)
    ib = int(np.argmax(score))
    pnl = sum(o["fixed"][ib]["oos_pnl"] for o in outs)
    ps = sum(o["fixed"][ib]["oos_ps"] for o in outs)
    pq = sum(o["fixed"][ib]["oos_pq"] for o in outs)
    Tp = pd.concat([o["fixed"][ib]["oos_trades"].assign(ticker=o["ticker"]) for o in outs], ignore_index=True)
    sens = pooled_sensitivity(X, V[ib], sizing, all_sr, strict_trials)
    pooled = dict(rule=V[ib], is_score=round(float(score[ib]), 2), pairs_with_is_history=n_is, sensitivity=sens,
                  stats=trade_stats(X, pnl, ps, pq, Tp, X.oos0, strict_trials, all_sr),
                  per_pair=[dict(ticker=o["ticker"], net=round(float(o["fixed"][ib]["oos_pnl"].sum()), 2),
                                 trades=len(o["fixed"][ib]["oos_trades"])) for o in outs])
    # most-chosen parameters in the walk-forward
    cc = pd.DataFrame(chosen["all"]) if chosen["all"] else pd.DataFrame()
    mode = {k: cc[k].value_counts().to_dict() for k in cc.columns} if len(cc) else {}
    elig = {o["ticker"]: f"{sum(r['eligible'] for r in o['folds'])}/{len(o['folds'])}" for o in outs}
    return dict(dataset=name, sizing=sizing, bars=X.n, start=str(X.idx[0]), end=str(X.idx[-1]),
                oos_start=str(X.idx[X.oos0]), folds=len(X.folds), variants=nV, families=list(FAMILIES),
                n_trials_lenient=lenient_trials, n_trials_strict=strict_trials, pairs=X.pairs,
                analysis=analysis, per_pair=per_pair, portfolio=portfolio, pooled_rule=pooled,
                chosen_param_counts={k: {str(a): int(b) for a, b in v.items()} for k, v in mode.items()},
                eligible_folds=elig, bond=dict(corr_full=round(X.bond_corr_full, 2),
                                               corr_now=round(float(pd.Series(X.bond_corr).dropna().iloc[-1]), 2),
                                               share_bars_negative=round(float(np.mean(X.allow_reg)), 2)),
                seconds=round(time.time() - t0, 1))


def bond_analysis():
    px = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True)[["QQQ", "TLT"]].dropna()
    r = np.log(px).diff().dropna()
    by_year = r.groupby(r.index.year).apply(lambda g: round(float(g.QQQ.corr(g.TLT)), 2)).to_dict()
    roll = r.QQQ.rolling(63).corr(r.TLT)
    return dict(corr_daily_full=round(float(r.QQQ.corr(r.TLT)), 2), corr_63d_now=round(float(roll.iloc[-1]), 2),
                corr_by_year={int(k): v for k, v in by_year.items() if k >= 2010},
                note="analysis + optional entry filter only (regime=True: entries only while rolling "
                     "QQQ-TLT return correlation < 0); TLT is never traded")


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if not np.isfinite(o) else float(o)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return o


def main(names):
    pairs, pair_tab = pick_pairs()
    print("pairs:", pairs, flush=True)
    res = dict(generated=time.strftime("%Y-%m-%d %H:%M %Z"), pairs=pair_tab, costs=asdict(COSTS),
               grid=dict(z_in=Z_IN, z_out=Z_OUT, z_stop=Z_STOP, beta=BETAS, regime=REGIME,
                         L={k: v["L"] for k, v in CFG.items()}, W={k: v["W"] for k, v in CFG.items()},
                         time_stop=f"{TS_K} x half-life (IS), clipped to [3, 4L] bars"),
               cfg=CFG, bond=bond_analysis(), datasets={}, beta_sizing={})
    for name in names:
        r = run_dataset(name, pairs, "shares")
        print(name, "done", r["seconds"], "s", {f: (r["portfolio"][f]["net"], r["portfolio"][f]["trades"],
                                                     r["portfolio"][f]["dsr"]) for f in FAMILIES}, flush=True)
        res["datasets"][name] = r
        rb = run_dataset(name, pairs, "beta")
        res["beta_sizing"][name] = dict(per_pair=rb["per_pair"], portfolio={f: {k: v for k, v in rb["portfolio"][f].items()
                                                                                  if k != "equity"} for f in FAMILIES},
                                        pooled_rule=rb["pooled_rule"])
        print(name, "beta-sizing done", flush=True)
    out = ROOT / "results"
    json.dump(_clean(res), open(out / "statarb.json", "w"), indent=1, default=str)
    rows = []
    for name, r in res["datasets"].items():
        for f in FAMILIES:
            for p in r["per_pair"][f]:
                rows.append(dict(dataset=name, family=f, sizing="1:1 shares", **{k: v for k, v in p.items() if k != "exits"}))
        for f in FAMILIES:
            for p in res["beta_sizing"][name]["per_pair"][f]:
                rows.append(dict(dataset=name, family=f, sizing="beta-neutral (side comparison)",
                                 **{k: v for k, v in p.items() if k != "exits"}))
    pd.DataFrame(rows).to_csv(out / "statarb_results.csv", index=False)
    pd.DataFrame([dict(dataset=n, **a) for n, r in res["datasets"].items() for a in r["analysis"]]).to_csv(
        out / "statarb_analysis.csv", index=False)
    tr = _G.get("trades_out", {})
    if tr:
        pd.concat([t.assign(dataset=n) for n, t in tr.items()], ignore_index=True).to_csv(out / "statarb_trades.csv", index=False)
    (ROOT / "docs").mkdir(exist_ok=True)
    open(ROOT / "docs/statarb_report.md", "w").write(build_report(_clean(res)))
    print("written results/statarb.json, statarb_results.csv, statarb_analysis.csv, statarb_trades.csv, "
          "docs/statarb_report.md", flush=True)


def _md(rows, cols, head=None):
    head = head or cols
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        out.append("| " + " | ".join("" if r.get(c) is None else (f"{r[c]:,.2f}" if isinstance(r.get(c), float) and c not in
                   ("coint_p_full", "coint_p_recent", "dsr", "dsr_lenient") else str(r[c])) for c in cols) + " |")
    return "\n".join(out)


PP_COLS = ["pair", "trades", "win_pct", "pf", "avg_win", "avg_loss", "net", "stock_leg", "qqq_leg", "max_dd", "sharpe",
           "dsr", "dsr_lenient", "hold_hours", "oos_days", "edge"]
PP_HEAD = ["pair", "trades", "win %", "PF", "avg win $", "avg loss $", "net $", "stock leg $", "QQQ leg $", "max DD $",
           "Sharpe", "DSR (strict)", "DSR (lenient)", "avg hold h", "OOS days", "edge"]
PORT_KEYS = ["trades", "win_pct", "pf", "net", "stock_leg", "qqq_leg", "max_dd", "sharpe", "sharpe_ci", "dsr", "oos_days"]


def build_report(res):
    L = ["# Statistical arbitrage: QQQ vs high-beta tickers (paper research, no edge claimed unless stated)", "",
         f"Generated {res['generated']} by `research/statarb_search.py`. Paper only: no orders, no keys.", ""]
    edges = [(n, f, p["pair"]) for n, d in res["datasets"].items() for f in FAMILIES for p in d["per_pair"][f] if p["edge"]]
    port_edge = [(n, f) for n, d in res["datasets"].items() for f in FAMILIES if d["portfolio"][f]["edge"]]
    L += ["## Verdict", "",
          ("**Edge found:** " + ", ".join(f"{p} ({n}, {f})" for n, f, p in edges)) if edges else
          "**No pair and no portfolio clears the edge bar** (strict DSR >= 0.95 with >= 30 OOS trades and >= 20 OOS days).",
          ""]
    if port_edge:
        L.append("Portfolio edge: " + ", ".join(f"{n} {f}" for n, f in port_edge))
    L += ["## Data caveats", "",
          "* 60m / 5m / daily are exchange stock prices (yfinance, US hours) standing in for the Hyperliquid perps; "
          "1000T_long is 1000-trade bars rebuilt from Hyperliquid 15m candle trade counts (no public trade tape). "
          "The live recorded tape (data/ticks/live) covers about one day so far, too short for the 20-day bar.",
          "* At 1 share each, the dollar exposure of each leg is the share price: a $100 ticker against a ~$650 QQQ "
          "share means the QQQ leg dominates the P&L. 'beta x price - QQQ' > 0 means the 1:1 pair is net long beta "
          "on a long-spread trade.", "",
          "## Rules tested", "",
          "* Spread `s = log(ticker) - beta_t * log(QQQ)`; `beta_t` = rolling OLS of log returns over W bars, or a "
          "Kalman random-walk beta with ~W-bar memory. `z = (s - mean_L) / std_L`, with the window re-computed using "
          "today's beta (no fake jumps when beta moves).",
          "* **Entry**: z <= -z_in -> long spread (long 1 ticker, short 1 QQQ); z >= +z_in -> short spread "
          "(short 1 ticker, long 1 QQQ). Optional bond filter: entries only while the rolling QQQ-TLT return "
          "correlation is negative (TLT is never traded).",
          "* **Exit**: spread back (long exits at z >= -z_out, short at z <= +z_out); **stop** at |z| >= z_stop "
          "(no re-entry until |z| < z_in); **time stop** at 3 x the in-sample OU half-life (clipped to [3, 4L] bars); "
          "flat at the end of every test window.",
          "* Fills: decided on a bar's close, filled at the NEXT bar's close, taker on both legs.",
          f"* Costs per leg per side: {res['costs']['taker_bps']} bp taker + {res['costs']['slip_bps']} bp slippage; "
          f"funding: longs pay {res['costs']['fund_long']*100:.1f}%/yr, shorts receive {res['costs']['fund_short']*100:.1f}%/yr.",
          f"* Grid: z_in {res['grid']['z_in']}, z_out {res['grid']['z_out']}, z_stop {res['grid']['z_stop']}, beta "
          f"{res['grid']['beta']}, bond filter {res['grid']['regime']}, L per dataset {res['grid']['L']}, W {res['grid']['W']}.",
          "* Walk-forward: each fold, every pair trades the variant with the best in-sample Sharpe (>= 5 IS trades, all "
          "data before the fold). **filtered** = only folds where the recent IS window shows Engle-Granger p <= 0.10 and "
          "half-life within limits; **all** = no cointegration filter. **pooled rule** = one variant per dataset picked "
          "once on pre-OOS data across all pairs, then run untouched over the whole OOS span.",
          "* DSR strict deflates by variants x 2 families x pairs x 4 datasets; lenient by that pair's variants x 2 families.",
          "* Sizing: 1 ticker share vs 1 QQQ share (your standing rule). Beta-neutral sizing (ticker notional = 1 QQQ "
          "share, QQQ shares = beta) is a side comparison only.", ""]
    L += ["## Pairs", "", _md(res["pairs"], ["t", "coin", "beta_1d", "corr_1d", "liq"],
                               ["ticker", "Hyperliquid coin", "daily beta (252d)", "corr", "median trades / 15m"]), "",
          "STX (para:STX) shows no trades in the Hyperliquid 15m candle file: thin, kept only because you listed it.", ""]
    b = res["bond"]
    L += ["## Bonds vs QQQ (analysis only)", "",
          f"Daily QQQ-TLT return correlation since 2010: {b['corr_daily_full']}; last 63 days: {b['corr_63d_now']}.", "",
          "By year: " + ", ".join(f"{k}: {v}" for k, v in b["corr_by_year"].items()), "",
          "Bonds were a reliable opposite of QQQ until 2020; from 2021 the correlation has been around zero to positive.", ""]
    for n, d in res["datasets"].items():
        L += [f"## {n}: {d['start'][:10]} to {d['end'][:10]}, out-of-sample from {d['oos_start'][:10]} ({d['folds']} folds)", "",
              "### Analysis", "",
              _md(d["analysis"], ["ticker", "beta_full", "beta_ols_now", "beta_kalman_now", "corr", "coint_p_full",
                                  "coint_p_recent", "pct_windows_coint_5pct", "half_life_bars", "half_life_hours", "hurst",
                                  "dollar_beta_gap"],
                  ["ticker", "beta (full)", "beta now (OLS)", "beta now (Kalman)", "corr", "coint p (full)",
                   "coint p (recent)", "% windows coint", "half-life bars", "half-life h", "Hurst",
                   "beta x price - QQQ ($, 1:1)"]), "",
              f"Bond filter: QQQ-TLT correlation over the beta window is negative on {d['bond']['share_bars_negative']*100:.0f}% of bars (now {d['bond']['corr_now']}).", ""]
        for f in FAMILIES:
            p = d["portfolio"][f]
            L += [f"### Walk-forward OOS, {f} (1:1 shares)", "", _md(d["per_pair"][f], PP_COLS, PP_HEAD), "",
                  "Portfolio (all pairs summed): " + ", ".join(f"{k} {p.get(k)}" for k in PORT_KEYS) +
                  f", exits {p.get('exits')}", ""]
        pr = d["pooled_rule"]
        L += ["### Pooled rule (picked once on pre-OOS data)", "", f"Rule: `{pr['rule']}` (IS score {pr['is_score']}).", "",
              "OOS: " + ", ".join(f"{k} {pr['stats'].get(k)}" for k in PORT_KEYS), ""]
        for k, v in pr.get("sensitivity", {}).items():
            L.append(f"* {k}: " + ", ".join(f"{a} {b_}" for a, b_ in v.items()))
        bs = res["beta_sizing"][n]["portfolio"]
        L += ["", "### Side comparison: beta-neutral sizing (not your 1:1 rule)", ""]
        for f in FAMILIES:
            L.append(f"* {f}: " + ", ".join(f"{k} {bs[f].get(k)}" for k in ("trades", "win_pct", "pf", "net", "stock_leg",
                                                                            "qqq_leg", "max_dd", "sharpe", "dsr")))
        L += ["", f"Parameters chosen by the walk-forward (count of pair-folds): {d['chosen_param_counts']}", "",
              f"Folds passing the cointegration filter: {d['eligible_folds']}", ""]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    if sys.argv[1:] == ["--report"]:       # rebuild docs/statarb_report.md from results/statarb.json
        open(ROOT / "docs/statarb_report.md", "w").write(build_report(json.load(open(ROOT / "results/statarb.json"))))
    else:
        main(sys.argv[1:] or DATASETS)
