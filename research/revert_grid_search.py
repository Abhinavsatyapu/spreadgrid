"""Mean-reversion pair grid (mode "revert"), walk-forward out-of-sample test, 1 share : 1 share.

The user's correction (2026-11-30): classic grid logic, buy low (entry) -> sell high (target) and
sell high (entry) -> buy low (target), on a QQQ-vs-ticker pair. See spreadgrid/revert_grid.py for the
exact rules and fill model. Three readings are tested side by side:
  qqq      QQQ-level grid, buy-low = long ticker / short QQQ (beta capture)
  qqq_inv  QQQ-level grid, legs inverted (buy-low = long QQQ / short ticker); QQQ leg rests as maker
  spread   grid on the 1:1 spread ticker - QQQ itself
Small sweep per (pair, kind): step x levels x zone (anchored / rolling) x range stop (off / on) = 24.
Each walk-forward fold picks the combo with the best in-sample Sharpe (>= 5 in-sample round trips)
and runs it with a freshly anchored grid on the next unseen window; positions still open at a fold's
end are closed at the bar close and counted as "stuck" (reason end_of_window).
Sensitivities (counted as trials for the deflated Sharpe): optimistic all-maker fills; QQQ leg sized
by dollar beta instead of 1 share (60m / 1000T only).
"Run it 24/7" check: one grid anchored at the OOS start and never re-anchored (anchored, no range stop,
middle step, 8 levels, the reference bot's behaviour), to measure stuck inventory honestly.

    python research/revert_grid_search.py [datasets...] -> results/revert_grid.json, results/revert_grid_pairs.csv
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))
from edge_search import boot_ci, dsr_sr0, psr  # noqa: E402
from grid_search import CAP, COSTS, Panel, daily_series  # noqa: E402
from spreadgrid.revert_grid import RevertParams, run_revert  # noqa: E402

TICKERS = ["MU", "AMD", "SNDK", "CRWV", "DELL", "LITE", "NVDA", "AVGO", "WDC", "STX"]
STEPS = {"1000T_long": (0.0025, 0.005, 0.01), "5m": (0.0025, 0.005, 0.01), "60m": (0.005, 0.01, 0.02),
         "daily": (0.01, 0.02, 0.04)}
KINDS = ("qqq", "qqq_inv", "spread")
LEVELS = (4, 8)
EDGE = dict(dsr=0.95, trades=30, days=20)


def combos(name, kind, fill="realistic", hedge="1:1", tsign=1):
    return [RevertParams(kind=kind, zone=z, step=s, max_levels=K, range_stop=b, fill=fill, hedge=hedge, tsign=tsign)
            for s, K, z, b in itertools.product(STEPS[name], LEVELS, ("anchored", "rolling"), (False, True))]


def dollar_beta(D, px, win):
    """Trailing beta x P/Q: QQQ-share equivalents per ticker share, known at each bar (no look-ahead).
    Negative for bonds (TLT)."""
    r = pd.DataFrame({"p": np.log(px), "q": np.log(D.Q)}).diff()
    b = (r["p"].rolling(win, min_periods=win // 2).cov(r["q"]) / r["q"].rolling(win, min_periods=win // 2).var()).shift(1)
    return (b * px / D.Q).bfill().fillna(1.0).to_numpy(float), b.bfill().fillna(1.0).to_numpy(float)


def decompose(D, px, T, kind, B, H=None, tsign=1):
    """Split each trade's P&L into
      beta   = st * (beta$ - h) * dQQQ   the beta gap: per share, how much more (or less) the ticker moves
                                         than the h QQQ shares hedging it (beta$ = trailing beta * P/Q,
                                         known at entry; h = 1 for 1:1)
      revert = st * (dP - beta$ * dQQQ)  the ticker's own move not explained by QQQ (pure spread mean
                                         reversion / idiosyncratic)
      costs  = remainder                 fees, slippage, funding, fill price vs bar close
    using bar closes at entry and exit. Returns per-trade arrays (beta, revert, costs)."""
    if not len(T):
        z = np.zeros(0)
        return z, z, z
    et, xt = T[:, 0].astype(int), T[:, 1].astype(int)
    sg = T[:, 2] * (-1.0 if kind == "qqq_inv" else 1.0)
    h = H[et] if H is not None else np.ones(len(T))
    st, sq = sg * tsign, -sg * h                      # ticker / QQQ shares (TLT reversed: tsign = -1)
    bd = B[et]
    dP, dQ = px[xt] - px[et], D.Q[xt] - D.Q[et]
    beta = (st * bd + sq) * dQ                         # = st*(beta$ - h)*dQ for a stock (tsign 1)
    rev = st * (dP - bd * dQ)
    return beta, rev, T[:, 3] - beta - rev


def sim(D, px, c: RevertParams, window=None, H=None, allow=None):
    return run_revert(px, D.Q, c, COSTS, D.bpy, window=window, H=H, allow=allow)


def walk_forward(D, px, cs, H=None, allow=None):
    full = [sim(D, px, c, H=H, allow=allow) for c in cs]
    oos = np.zeros(D.n); nopen = np.zeros(D.n); gross = np.zeros(D.n); unrl = np.zeros(D.n)
    trades, picks = [], []
    for a, b in D.folds:
        tr = D.idx < a
        if tr.sum() < 20:
            continue
        ai = int(np.searchsorted(D.idx, a))
        sh = np.full(len(cs), np.nan)
        for i, (pnl, T, *_ ) in enumerate(full):
            x = pnl[tr]
            ntr = int((T[:, 1] < ai).sum()) if len(T) else 0
            if x.std() > 0 and ntr >= 5:
                sh[i] = x.mean() / x.std()
        if not np.isfinite(sh).any():
            continue
        k = int(np.nanargmax(sh))
        bi = int(np.searchsorted(D.idx, b))
        if ai >= D.n - 1:
            break
        pnl, T, no, gr, un = sim(D, px, cs[k], window=(ai, min(bi, D.n - 1)), H=H, allow=allow)
        oos += pnl; nopen = np.maximum(nopen, no); gross = np.maximum(gross, gr); unrl += un
        if len(T):
            trades.append(T)
        picks.append({"test": [str(a)[:10], str(b)[:10]], "params": cs[k].to_dict()})
    T = np.vstack(trades) if trades else np.zeros((0, 8))
    return oos, T, picks, nopen, gross, unrl


def metrics(D, oos, T, nopen=None, gross=None, unrl=None):
    d = daily_series(D, oos).to_numpy()
    m = D.idx >= D.oos_start
    cum = np.cumsum(oos[m]); eq = CAP + cum
    dd = eq - np.maximum.accumulate(eq)
    tp = T[:, 3] if len(T) else np.array([])
    rs = T[:, 6] if len(T) else np.array([])
    wins, losses = tp[tp > 0], tp[tp < 0]
    rt = tp[rs == 1]
    out = {
        "_d": d,
        "sharpe": float(d.mean() / d.std() * math.sqrt(D.ann)) if len(d) > 2 and d.std() > 0 else float("nan"),
        "sharpe_ci95": boot_ci(d, D.ann, block=5), "sr_daily": float(d.mean() / d.std()) if len(d) > 2 and d.std() > 0 else float("nan"),
        "days": int(len(d)), "pnl": float(oos[m].sum()), "max_dd_usd": float(dd.min()) if len(dd) else 0.0,
        "trades": int(len(tp)), "round_trips_at_target": int((rs == 1).sum()),
        "range_stops": int((rs == 2).sum()), "stuck_closed_at_window_end": int((rs == 4).sum()),
        "stuck_pnl": float(tp[rs == 4].sum()) if len(tp) else 0.0, "range_stop_pnl": float(tp[rs == 2].sum()) if len(tp) else 0.0,
        "target_pnl": float(rt.sum()) if len(rt) else 0.0,
        "win_rate": float((tp > 0).mean()) if len(tp) else float("nan"),
        "win_rate_target_round_trips": float((rt > 0).mean()) if len(rt) else float("nan"),
        "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else (float("inf") if len(wins) else float("nan")),
        "avg_win": float(wins.mean()) if len(wins) else float("nan"),
        "avg_loss": float(losses.mean()) if len(losses) else float("nan"),
        "avg_trade": float(tp.mean()) if len(tp) else float("nan"),
        "trade_t": float(tp.mean() / (tp.std(ddof=1) / math.sqrt(len(tp)))) if len(tp) > 2 and tp.std() > 0 else float("nan"),
    }
    if nopen is not None:
        out.update(max_open_pairs=int(nopen[m].max()) if m.any() else 0, max_gross_usd=float(gross[m].max()) if m.any() else 0.0,
                   worst_open_pnl=float(unrl[m].min()) if m.any() else 0.0)
    return out


def run_24_7(D, px, kind, Bd, H=None, tsign=1):
    """One grid anchored at the OOS start, never re-anchored, no range stop (reference-bot style)."""
    a = int(np.searchsorted(D.idx, D.oos_start))
    st = np.flatnonzero(np.isfinite(px[a:]))
    if not len(st):
        return None
    a += int(st[0])
    out = {}
    for zone in ("anchored", "rolling"):
        c = RevertParams(kind=kind, zone=zone, step=STEPS[D.name][1], max_levels=8, range_stop=False, tsign=tsign)
        pnl, T, no, gr, un = sim(D, px, c, window=(a, D.n - 1), H=H)
        rs = T[:, 6] if len(T) else np.array([])
        tp = T[:, 3] if len(T) else np.array([])
        eq = np.cumsum(pnl[a:]); dd = eq - np.maximum.accumulate(eq)
        bt, rv, cs_ = decompose(D, px, T, kind, Bd, H, tsign)
        out[zone] = {"params": c.to_dict(), "start": str(D.idx[a]), "end": str(D.idx[-1]),
                     "round_trips": int((rs == 1).sum()), "realized_round_trip_pnl": float(tp[rs == 1].sum()),
                     "round_trip_win_rate": float((tp[rs == 1] > 0).mean()) if (rs == 1).any() else float("nan"),
                     "open_at_end": int((rs == 4).sum()), "open_pnl_at_end": float(tp[rs == 4].sum()),
                     "total_pnl": float(pnl.sum()), "max_open_pairs": int(no.max()), "max_gross_usd": float(gr.max()),
                     "worst_open_pnl": float(un.min()), "max_dd_usd": float(dd.min()),
                     "beta_pnl": float(bt.sum()), "revert_pnl": float(rv.sum()), "cost_fill_funding_pnl": float(cs_.sum())}
    return out


def _cb(rq, rp):
    ok = np.isfinite(rq) & np.isfinite(rp)
    if ok.sum() < 10 or np.var(rq[ok]) == 0:
        return {"n": int(ok.sum()), "corr": float("nan"), "beta": float("nan")}
    return {"n": int(ok.sum()), "corr": float(np.corrcoef(rq[ok], rp[ok])[0, 1]),
            "beta": float(np.cov(rp[ok], rq[ok])[0, 1] / np.var(rq[ok], ddof=1))}


def tlt_regimes(D):
    """QQQ-TLT return correlation and TLT beta to QQQ: whole sample, OOS, QQQ up/down trend (vs its
    trailing 200-bar mean), by calendar year (2022 = stocks and bonds fell together), rolling share
    of windows with negative correlation, and the TLT dollar beta per share (beta x TLT / QQQ)."""
    q, b = pd.Series(D.Q, D.idx), D.bond.astype(float)
    rq, rb = np.log(q).diff().to_numpy(), np.log(b).diff().to_numpy()
    out = {"all": _cb(rq, rb)}
    m = D.idx >= D.oos_start
    out["oos"] = _cb(rq[m], rb[m])
    up = (q > q.rolling(200, min_periods=50).mean()).to_numpy()
    out["qqq_uptrend"] = _cb(rq[up], rb[up]); out["qqq_downtrend"] = _cb(rq[~up], rb[~up])
    big = np.abs(rq) > np.nanpercentile(np.abs(rq), 90)
    out["qqq_big_moves_top10pct"] = _cb(rq[big], rb[big])
    yrs = pd.Index(D.idx).year
    out["by_year"] = {int(y): _cb(rq[yrs == y], rb[yrs == y]) for y in sorted(set(yrs))}
    w = D.beta_win[0]
    rc = pd.Series(rq).rolling(w).corr(pd.Series(rb))
    out["rolling_corr"] = {"window_bars": w, "share_negative": float((rc < 0).mean()), "median": float(rc.median()),
                           "p10": float(rc.quantile(0.1)), "p90": float(rc.quantile(0.9)), "now": float(rc.iloc[-1])}
    beta_all = out["all"]["beta"]
    out["dollar_beta_per_share_now"] = float(beta_all * b.iloc[-1] / q.iloc[-1]) if beta_all == beta_all else float("nan")
    out["tlt_now"], out["qqq_now"] = float(b.iloc[-1]), float(q.iloc[-1])
    return out


def main(names):
    path = ROOT / "results/revert_grid.json"
    res = json.load(open(path)) if path.exists() else {}
    rows = []
    for name in names:
        t0 = time.time()
        D = Panel(name)
        info = {"bars": D.n, "start": str(D.idx[0]), "end": str(D.idx[-1]), "oos_start": str(D.oos_start), "folds": len(D.folds)}
        print(f"[{name}] {info}", file=sys.stderr)
        series, full, pair_beta = {}, {}, {}
        n_combos = 0
        legs = [(tk, D.P[:, D.cols.index(tk)], 1) for tk in TICKERS if tk in D.cols
                and np.isfinite(D.S[tk].to_numpy()[D.idx >= D.oos_start]).sum() >= 50]
        # bonds are NOT traded (user, 2026-11-30): TLT is analysis only (tlt_regimes below)
        res_regime = tlt_regimes(D)
        for tk, px, tsign in legs:
            Bd, Braw = dollar_beta(D, px, D.beta_win[0])
            lo = 0.05 if tk.startswith("TLT") else 0.2
            Hb = np.clip(tsign * Bd, lo, 5.0) if name in ("60m", "1000T_long") else None
            m = D.idx >= D.oos_start
            pair_beta[tk] = {"beta_median_oos": float(np.nanmedian(Braw[m])), "dollar_beta_per_share_median_oos": float(np.nanmedian(Bd[m])),
                             "beta_now": float(Braw[-1]), "dollar_beta_per_share_now": float(Bd[-1]),
                             "ticker_px_now": float(px[-1]), "qqq_now": float(D.Q[-1]), "tsign": tsign}
            full[tk] = {}
            for kind in KINDS:
                runs = [("realistic", "1:1", None), ("optimistic", "1:1", None)]
                if Hb is not None and kind != "qqq_inv":
                    runs.append(("realistic", "beta", Hb))
                for fill, hedge, H in runs:
                    cs = combos(name, kind, fill, hedge, tsign); n_combos += len(cs)
                    oos, T, picks, no, gr, un = walk_forward(D, px, cs, H=H)
                    s = metrics(D, oos, T, no, gr, un)
                    bt, rv, cs_ = decompose(D, px, T, kind, Bd, H, tsign)
                    gross_abs = abs(bt.sum()) + abs(rv.sum())
                    s.update(beta_pnl=float(bt.sum()), revert_pnl=float(rv.sum()), cost_fill_funding_pnl=float(cs_.sum()),
                             beta_share=float(bt.sum() / gross_abs) if gross_abs > 0 else float("nan"))
                    s.update(pair=tk, kind=kind, fill=fill, hedge=hedge, picks=picks[-4:], n_combos=len(cs))
                    series[f"{tk}|{kind}|{fill}|{hedge}"] = s
                full[tk][kind] = run_24_7(D, px, kind, Bd, tsign=tsign)
            print(f"  {tk} done ({time.time() - t0:.0f}s)", file=sys.stderr)
        srs = [s["sr_daily"] for s in series.values() if s["sr_daily"] == s["sr_daily"]]
        sr0 = dsr_sr0(srs, max(2, len(series)))
        for k, s in series.items():
            d = s.pop("_d")
            s["dsr"] = psr(d, sr0)
            s["edge"] = bool(s["dsr"] == s["dsr"] and s["dsr"] >= EDGE["dsr"] and s["trades"] >= EDGE["trades"] and s["days"] >= EDGE["days"])
            rows.append({"dataset": name, **{kk: v for kk, v in s.items() if kk not in ("picks", "sharpe_ci95")},
                         "sharpe_ci_lo": s["sharpe_ci95"][0], "sharpe_ci_hi": s["sharpe_ci95"][1]})
        res[name] = {"info": info, "n_series": len(series), "n_combos_tested": n_combos, "sr0_deflated_daily": sr0,
                     "series": series, "run_24_7": full, "pair_beta": pair_beta,
                     "tlt_regime": res_regime}
        print(f"[{name}] {len(series)} series, {n_combos} combos, {time.time() - t0:.0f}s", file=sys.stderr)
        json.dump(res, open(path, "w"), indent=1, default=str)
    out = pd.DataFrame(rows)
    csv = ROOT / "results/revert_grid_pairs.csv"
    if csv.exists():
        old = pd.read_csv(csv)
        out = pd.concat([old[~old["dataset"].isin(names)], out])
    out.to_csv(csv, index=False)
    return res


if __name__ == "__main__":
    main(sys.argv[1:] or ["60m", "1000T_long", "5m", "daily"])
