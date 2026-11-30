"""Does the anchored pair grid work? Walk-forward out-of-sample test, 1 share : 1 share.

Datasets (stock-equivalent prices):
  1000T_long  Hyperliquid 1000-trade bars, 52 days (candle trade-count proxy)
  5m          yfinance 5-minute bars, Sep - Nov 2026
  60m         yfinance 60-minute bars, Jan 2024 - Nov 2026 (OOS from Jul 2024)
  daily       daily closes 2010 - 2026 (OOS 2013 - 2026)
Each fold picks the parameter combo with the best in-sample Sharpe (>= 5 IS trades) and runs it,
with a freshly anchored grid, on the next unseen window. Variants: trend grid (the user's rule)
with maker limit fills on the QQQ leg (+ a queue-miss stress test), with taker fills, MU only vs
best-beta names, each side alone, and the classic mean-reverting grid. Baselines: beta_capture
(both sides, no bond filter) through the same walk-forward, and buy-and-hold long 1 MU / short 1
QQQ over the same OOS span. Statistics: daily P&L Sharpe, block bootstrap CI, trade t-stat, PSR,
deflated Sharpe over all grid variants tested.

    python research/grid_search.py [datasets...]  -> results/anchored_grid.json, config/grid_rules.json
"""
from __future__ import annotations

import itertools
import json
import math
import multiprocessing as mp
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))
from edge_search import boot_ci, dsr_sr0, psr, sim_bc, bc_grid  # noqa: E402
from spreadgrid.anchored_grid import GridParams, run_grid  # noqa: E402
from spreadgrid.beta_capture import BCParams, Prepared, dollar_beta, scores  # noqa: E402
from spreadgrid.tickbars import bars_from_candles  # noqa: E402
from spreadgrid.vector import Costs  # noqa: E402

U = json.load(open(ROOT / "config/perp_universe.json"))
NOT_TRADED = {"QQQ", "TLT", "IEF", "SPY"} | set(U.get("watch_only", []))
COSTS = Costs.perps()
CAP = 500_000.0


class Panel:
    def __init__(self, name):
        self.name = name
        if name == "1000T_long":
            df = pd.read_csv(ROOT / "data/ticks/candles_15m.csv.gz", index_col=0, parse_dates=True)
            fac = json.load(open(ROOT / "data/ticks/factors.json"))["factors"]
            px = bars_from_candles(df, 1000, factors=fac).drop(columns="_trades")
            self.ann, self.beta_win = 365, [48, 96]
        else:
            f = {"5m": "data/intraday/close_5m.csv.gz", "60m": "data/intraday/close_60m.csv.gz",
                 "daily": "data/universe/close_1d.csv"}[name]
            px = pd.read_csv(ROOT / f, index_col=0, parse_dates=True)
            if name == "daily":
                px = px.loc["2010-01-01":]
            self.ann = 252
            self.beta_win = {"5m": [390, 780], "60m": [70, 140], "daily": [63, 126]}[name]
        px = px[px["QQQ"].notna()]
        self.q = px["QQQ"].astype(float)
        self.bond = (px["TLT"] if "TLT" in px else px["IEF"]).astype(float).ffill()
        S = px[[c for c in px.columns if c not in NOT_TRADED and c in U["map"]]].ffill(limit=3)
        self.S = S.loc[:, S.notna().sum() > 50]
        self.cols = list(self.S.columns)
        self.P, self.Q = self.S.ffill().to_numpy(float), self.q.to_numpy(float)   # last price while a pair is open
        self.idx = px.index
        self.n = len(px)
        days = (self.idx[-1] - self.idx[0]).total_seconds() / 86400
        self.bpy = self.n / days * (365 if name == "1000T_long" else 365)   # bars per calendar year
        self.folds = self._folds()
        self.oos_start = self.folds[0][0]
        self.rth = np.ones(self.n, bool)
        self.vol_hi = np.ones(self.n, bool)
        self._sel = {}

    def _folds(self):
        idx, tz = self.idx, self.idx.tz
        if self.name == "daily":
            return [(pd.Timestamp(f"{y}-01-01", tz=tz), pd.Timestamp(f"{y + 1}-01-01", tz=tz)) for y in range(2013, 2027)]
        if self.name == "60m":
            out, a = [], pd.Timestamp("2024-07-01", tz=tz)
            while a < idx[-1]:
                out.append((a, a + pd.DateOffset(months=3))); a = a + pd.DateOffset(months=3)
            return out
        if self.name == "5m":
            days = pd.DatetimeIndex(sorted(set(idx.normalize())))
            return [(days[i], days[i + 5] if i + 5 < len(days) else days[-1] + pd.Timedelta(days=1)) for i in range(20, len(days), 5)]
        out, a = [], idx[0] + pd.Timedelta(days=14)
        while a < idx[-1]:
            out.append((a, a + pd.Timedelta(days=7))); a += pd.Timedelta(days=7)
        return out

    def selection(self, select: str, beta_win: int):
        """Per-bar ticker index for risk-on pairs (best upside beta, dollar beta >= 1.25) and risk-off
        pairs (best downside beta), from betas known at that bar."""
        k = (select, beta_win)
        if k in self._sel:
            return self._sel[k]
        if select in ("dyn", "dyn_beta"):
            # per bar: the ONE ticker a new level would pair with QQQ. dyn = highest expected $ spread
            # capture per 1% QQQ move at 1:1 shares ((beta_up*P - Q) up, (beta_dn*P - Q) down);
            # dyn_beta = highest raw upside / downside beta (ignores the 1:1 price mismatch)
            cols = [c for c in PAIRS if c in self.cols]
            prep = Prepared(self.S[cols], self.q, self.bond, beta_win, 10)
            b = prep.b
            Px = self.S[cols].to_numpy(float)
            with np.errstate(invalid="ignore"):
                ok = b["corr"].to_numpy() >= 0.4
                if select == "dyn":
                    su = np.where(ok, b["beta_up"].to_numpy() * Px - self.Q[:, None], np.nan)
                    sd = np.where(ok, b["beta_dn"].to_numpy() * Px - self.Q[:, None], np.nan)
                    su, sd = np.where(su > 0, su, np.nan), np.where(sd > 0, sd, np.nan)
                else:
                    su = np.where(ok, b["beta_up"].to_numpy(), np.nan)
                    sd = np.where(ok, b["beta_dn"].to_numpy(), np.nan)
            ix = np.array([self.cols.index(c) for c in cols])
            def pick(a):
                good = np.isfinite(a).any(1)
                return np.where(good, ix[np.nanargmax(np.where(np.isfinite(a), a, -1e18), 1)], -1)
            on, off = pick(su), pick(sd)
        elif select != "top":
            tk, _, gate = select.partition("|")
            j = self.cols.index(tk) if tk in self.cols else -1
            on = off = np.full(self.n, j)
            if gate and j >= 0:                      # open a level only while the pair's dollar beta >= 1.25
                prep = Prepared(self.S[[tk]], self.q, self.bond, beta_win, 10)
                b = prep.b
                px, qq = self.S[tk].to_numpy(float), self.Q
                with np.errstate(invalid="ignore"):
                    ok_on = (b["beta_up"][tk].to_numpy() * px / qq >= 1.25) & (b["corr"][tk].to_numpy() >= 0.4)
                    ok_off = (b["beta_dn"][tk].to_numpy() * px / qq >= 1.25) & (b["corr"][tk].to_numpy() >= 0.4)
                on = np.where(ok_on, j, -1); off = np.where(ok_off, j, -1)
        else:
            prep = Prepared(self.S, self.q, self.bond, beta_win, 10)
            p = BCParams(beta_win=beta_win, sizing="shares")
            sl, ss = prep.score(p)
            def pick(sc):
                a = sc.to_numpy(float)
                ok = np.isfinite(a).any(1)
                return np.where(ok, np.nanargmax(np.where(np.isfinite(a), a, -1e18), 1), -1)
            on, off = pick(sl), pick(ss)
        self._sel[k] = (on, off)
        return self._sel[k]


def grid_combos(D: Panel, **fix):
    if D.name == "daily":
        steps = [("pct", s) for s in (0.01, 0.02, 0.04)]
        targets = [("pct", t) for t in (0.01, 0.02, 0.04, 0.08)]
        resets = [0, 63]
    else:
        st = {"1000T_long": (0.0025, 0.005, 0.01), "5m": (0.0025, 0.005, 0.01), "60m": (0.005, 0.01, 0.02)}[D.name]
        su = {"1000T_long": (2.0, 4.0, 8.0), "5m": (2.0, 4.0, 8.0), "60m": (3.0, 6.0, 12.0)}[D.name]
        steps = [("pct", s) for s in st] + [("usd", s) for s in su]
        targets = [("usd", t) for t in ((1.0, 2.0, 4.0, 8.0) if D.name != "60m" else (2.0, 4.0, 8.0, 16.0))]
        resets = [0, {"1000T_long": 96, "5m": 78, "60m": 35}[D.name]]
    out = []
    for (sm, s), (tm, t), K, stop_m, R, bw in itertools.product(steps, targets, [2, 4, 8], [0.0, 2.0], resets, D.beta_win[:1]):
        out.append(dict(step_mode=sm, step=s, target_mode=tm, target=t, max_levels=K, stop=stop_m * t,
                        reset_bars=R, beta_win=bw, **fix))
    return out


_G: dict = {}


def sim(D: Panel, c: dict, window=None):
    if c.get("_bc"):
        p = {k: v for k, v in c.items() if k != "_bc"}
        if window:
            p["_win"] = window
        pnl, T = sim_bc(D, p)
        return pnl, T
    bw = c["beta_win"]
    gp = GridParams(**{k: v for k, v in c.items() if k in GridParams.__dataclass_fields__})
    on, off = D.selection(gp.select, bw)
    pnl, T = run_grid(D.P, D.Q, on, off, gp, COSTS, D.bpy, window=window)
    return pnl, T


def _ev(args):
    i, c = args
    pnl, T = sim(_G["D"], c)
    return i, pnl, len(T)


def walk_forward(D: Panel, combos):
    _G["D"] = D
    for c in combos:                                   # warm caches before forking
        if c.get("_bc"):
            sim_bc(D, c); break
        D.selection(c.get("select", "top"), c["beta_win"]); break
    M = np.zeros((len(combos), D.n)); ntr = np.zeros(len(combos))
    with mp.get_context("fork").Pool(8) as pool:
        for i, pnl, nt in pool.imap_unordered(_ev, list(enumerate(combos)), chunksize=4):
            M[i], ntr[i] = pnl, nt
    oos = np.zeros(D.n); trades = []; picks = []
    day = pd.Series(np.arange(D.n), index=D.idx)
    for a, b in D.folds:
        tr = D.idx < a
        if tr.sum() < 20:
            continue
        mu, sd = M[:, tr].mean(1), M[:, tr].std(1)
        # in-sample trade count proxy: combos must have traded at all
        sh = np.where((sd > 0) & (ntr >= 5), mu / np.where(sd > 0, sd, 1), np.nan)
        if not np.isfinite(sh).any():
            continue
        j = int(np.nanargmax(sh))
        ai, bi = int(np.searchsorted(D.idx, a)), int(np.searchsorted(D.idx, b))
        if ai >= D.n - 1:
            break
        pnl, T = sim(D, combos[j], window=(ai, min(bi, D.n - 1)))
        oos += pnl
        if len(T):
            trades.append(T)
        picks.append({"test": [str(a)[:10], str(b)[:10]], "params": combos[j]})
    T = np.vstack(trades) if trades else np.zeros((0, 8))
    return oos, T, picks


def daily_series(D, pnl):
    m = D.idx >= D.oos_start
    s = pd.Series(pnl[m], index=D.idx[m])
    return s.groupby(s.index.date).sum()


def summarize(D, oos, T, picks, grid_n):
    d = daily_series(D, oos).to_numpy()
    m = D.idx >= D.oos_start
    eq = CAP + np.cumsum(oos[m])
    dd = eq - np.maximum.accumulate(eq)
    tp = T[:, 4] if len(T) else np.array([]); g = T[:, 5] if len(T) else np.array([])
    side = T[:, 3] if len(T) else np.array([])
    bps = tp / np.where(g > 0, g, np.nan) * 1e4
    rs = T[:, 7] if len(T) and T.shape[1] > 7 else np.array([])
    curve_i = np.flatnonzero(m)
    stp = max(1, len(curve_i) // 300)
    return {
        "_d": d,
        "sharpe": float(d.mean() / d.std() * math.sqrt(D.ann)) if len(d) > 2 and d.std() > 0 else float("nan"),
        "sharpe_ci95": boot_ci(d, D.ann, block=5), "psr0": psr(d), "sr_daily": float(d.mean() / d.std()) if d.std() > 0 else float("nan"),
        "days": int(len(d)), "pnl": float(oos[m].sum()), "return_pct_on_500k": float(oos[m].sum() / CAP * 100),
        "max_dd_usd": float(dd.min()), "trades": int(len(T)),
        "win_rate": float((tp > 0).mean()) if len(tp) else float("nan"),
        "avg_trade_usd": float(tp.mean()) if len(tp) else float("nan"),
        "avg_trade_bps": float(np.nanmean(bps)) if len(bps) else float("nan"),
        "trade_t": float(np.nanmean(bps) / (np.nanstd(bps, ddof=1) / math.sqrt(len(bps)))) if len(bps) > 2 else float("nan"),
        "pnl_risk_on_pairs": float(tp[side > 0].sum()) if len(tp) else 0.0,
        "pnl_risk_off_pairs": float(tp[side < 0].sum()) if len(tp) else 0.0,
        "trades_risk_on": int((side > 0).sum()), "trades_risk_off": int((side < 0).sum()),
        "exits": {k: int((rs == v).sum()) for k, v in (("target", 1), ("stop", 2), ("grid_reset", 3), ("window_end", 4))} if len(rs) else {},
        "grid": grid_n, "last_pick": picks[-1]["params"] if picks else None, "picks": picks[-6:],
        "curve": [[str(D.idx[i]), round(float(v), 2)] for i, v in zip(curve_i[::stp], np.cumsum(oos[m])[::stp])],
    }


def hold_baseline(D: Panel, ticker="MU"):
    """Long 1 MU / short 1 QQQ from the OOS start to the end (taker in and out, funding)."""
    if ticker not in D.cols:
        return None
    j = D.cols.index(ticker)
    a = int(np.searchsorted(D.idx, D.oos_start))
    if not np.isfinite(D.P[a:, j]).any():
        return None
    P, Q = pd.Series(D.P[:, j]).ffill().to_numpy(), D.Q
    pnl = np.zeros(D.n)
    fl, fs = COSTS.funding_long_annual / D.bpy, COSTS.funding_short_annual / D.bpy
    st = next(i for i in range(a, D.n) if np.isfinite(P[i]))
    c = (COSTS.fee_bps + COSTS.slippage_bps) * 1e-4
    pnl[st] -= (P[st] + Q[st]) * c
    for t in range(st + 1, D.n):
        pnl[t] += (P[t] - P[t - 1]) - (Q[t] - Q[t - 1]) - P[t] * fl + Q[t] * fs
    lastp = P[np.flatnonzero(np.isfinite(P))[-1]]
    pnl = np.nan_to_num(pnl)
    pnl[-1] -= (lastp + Q[-1]) * c
    T = np.array([[st, D.n - 1, j, 1, pnl.sum(), P[st] + Q[st], 0, 4]])
    return pnl, T


PAIRS = ["MU", "AMD", "SNDK", "DELL", "NVDA", "LITE", "AVGO", "WDC"]
KINDS = {"trend, maker QQQ leg (user's rule)": dict(mode="trend", fill="maker"),
         "trend, both legs at once (taker)": dict(mode="trend", fill="taker"),
         "trend, maker, dollar-beta gate": dict(mode="trend", fill="maker", gate=1),
         "revert (classic buy-low/sell-high)": dict(mode="revert", fill="taker")}


def variants(D):
    """One grid per pair: QQQ vs ONE ticker, 1 share each, both legs entered and exited together."""
    V = {}
    for t in PAIRS:
        if t not in D.cols or np.isfinite(D.S[t].to_numpy()[D.idx >= D.oos_start]).sum() < 50:
            continue
        for kname, kw in KINDS.items():
            kw = dict(kw)
            sel = t + ("|gate" if kw.pop("gate", 0) else "")
            V[f"grid QQQ/{t}: {kname}"] = grid_combos(D, select=sel, **kw)
    # choosing the pair: static (walk-forward picks the best single pair in-sample, each fold) vs
    # dynamic (each new level pairs QQQ with the ticker of highest upside / downside beta right now)
    pairs = [t for t in PAIRS if t in D.cols]
    V["choice: static best pair (walk-forward), trend maker"] = [dict(c, select=t) for t in pairs
                                                                  for c in grid_combos(D, mode="trend", fill="maker")]
    V["choice: dynamic, highest $ capture (up/down beta x price), trend maker"] = grid_combos(D, mode="trend", fill="maker", select="dyn")
    V["choice: dynamic, highest raw up/down beta, trend maker"] = grid_combos(D, mode="trend", fill="maker", select="dyn_beta")
    bc = [dict(c, _bc=1, beta_win=b) for c in bc_grid(D, bond_filter=False, reverse=True) for b in D.beta_win[:1]]
    for c in bc:
        c.pop("beta_win", None); c["beta_win"] = D.beta_win[0]
    seen, uniq = set(), []
    for c in bc:
        k = json.dumps(c, sort_keys=True)
        if k not in seen:
            seen.add(k); uniq.append(c)
    V["baseline: beta_capture (both sides, no bond filter)"] = uniq
    return V


def main(names):
    path = ROOT / "results/anchored_grid.json"
    out = json.load(open(path)) if path.exists() else {}
    for name in names:
        t0 = time.time()
        D = Panel(name)
        info = {"bars": D.n, "tickers": len(D.cols), "start": str(D.idx[0]), "end": str(D.idx[-1]),
                "oos_start": str(D.oos_start), "folds": len(D.folds),
                "qqq_oos_start": float(D.Q[np.searchsorted(D.idx, D.oos_start)]), "qqq_end": float(D.Q[-1])}
        print(f"[{name}] {info}", file=sys.stderr)
        rows = {}
        for vname, combos in variants(D).items():
            oos, T, picks = walk_forward(D, combos)
            s = summarize(D, oos, T, picks, len(combos))
            rows[vname] = s
            print(f"  {vname:56s} sh={s['sharpe']:6.2f} CI{[round(x, 1) for x in s['sharpe_ci95']]} pnl=${s['pnl']:9.0f} "
                  f"dd=${s['max_dd_usd']:8.0f} tr={s['trades']:5d} win={s['win_rate']:.2f} bps={s['avg_trade_bps']:6.1f} "
                  f"t={s['trade_t']:5.2f} on/off ${s['pnl_risk_on_pairs']:.0f}/${s['pnl_risk_off_pairs']:.0f} ({time.time() - t0:.0f}s)", file=sys.stderr)
        grid_rows = {k: r for k, r in rows.items() if k.startswith("grid")}
        choice_rows = {k: r for k, r in rows.items() if k.startswith("choice")}
        best = max(grid_rows, key=lambda k: grid_rows[k]["sharpe"] if grid_rows[k]["sharpe"] == grid_rows[k]["sharpe"] else -1e9)
        bc = variants(D)[best]
        if bc and bc[0].get("fill") == "maker" and bc[0].get("mode") == "trend":
            oos, T, picks = walk_forward(D, [dict(c, miss_p=0.3, through_bp=3.0) for c in bc])
            s = summarize(D, oos, T, picks, len(bc))
            rows[f"stress: {best[5:]} with 30% of limit fills missed"] = s
            print(f"  stress {best:50s} sh={s['sharpe']:6.2f} pnl=${s['pnl']:9.0f}", file=sys.stderr)
        for k, r in grid_rows.items():
            tk = k.split("/")[1].split(":")[0]
            h = hold_baseline(D, tk)
            r["pair"] = tk
            r["hold_pair_pnl"] = float(h[0][D.idx >= D.oos_start].sum()) if h else None
        hb = hold_baseline(D)
        if hb:
            s = summarize(D, hb[0], hb[1], [], 1)
            rows["baseline: buy-and-hold long 1 MU / short 1 QQQ"] = s
            print(f"  {'hold MU/QQQ':56s} sh={s['sharpe']:6.2f} pnl=${s['pnl']:9.0f} dd=${s['max_dd_usd']:8.0f}", file=sys.stderr)
        trials = {**grid_rows, **choice_rows}
        sr0 = dsr_sr0([r["sr_daily"] for r in trials.values() if r["sr_daily"] == r["sr_daily"]], max(2, len(trials)))
        for k, r in rows.items():
            d = r.pop("_d")
            r["dsr"] = psr(d, sr0) if k in trials else None
        out[name] = {"info": info, "n_grid_variants": len(trials), "sr0_deflated_daily": sr0, "variants": rows}
        json.dump(out, open(path, "w"), indent=1, default=str)
    return out


if __name__ == "__main__":
    main(sys.argv[1:] or ["1000T_long", "5m", "60m", "daily"])
