"""One optimized anchored-grid pair engine, with every research finding as a switchable component,
jointly tuned by nested walk-forward, plus an ablation table.

Every trade is still ONE atomic pair: 1 share of one ticker vs 1 share of QQQ, both legs in and out
together, one pair per grid level.

Components (flags):
  pair      pair choice by live upside / downside beta x price ($ capture at 1:1 shares) among liquid
            high-beta names, only names with corr >= 0.4 and a STABLE beta (rolling std of beta / |beta|
            below the cross-sectional median). Off: the user's pair, QQQ/MU.
  regime    confirmed QQQ EMA trend (8/89, 0.1% threshold, 2-bar confirmation; fixed, not tuned):
            risk-on levels only in an up-trend, risk-off levels only in a down-trend.
  bond      TLT divergence: risk-on only while bonds trend down, risk-off only while bonds trend up.
  atr       volatility-scaled grid: step = k x ATR (EMA of |dQQQ|, 20 bars) frozen at each anchor;
            k grid calibrated on pre-OOS data to span the same sizes as the fixed % steps.
            Off: fixed % step. Targets/stops are always multiples of the step.
  reanchor  allow a time-based re-anchor (after R bars) besides the max-levels breach.
  tod       US hours only, skipping the first 15 and last 30 minutes (intraday sets).
  earn      no new pair in a ticker within +-1 day of its earnings date (dates exist 2021+ only).
  tstop     time-stop: close a pair after H bars.
  flip      close open pairs when the confirmed QQQ regime flips against them.
  maker     QQQ leg as a resting limit at the level (trade-through + queue model). Off: both legs taker.

Nested walk-forward:
  inner  : for every component set, each outer fold picks the best parameter combo on all earlier
           data (in-sample Sharpe, >= 5 trades) and trades it on the unseen fold (= grid_search WF).
  outer  : the "nested" engine picks, at each fold, the component set whose walk-forward OOS record
           on EARLIER folds is best, then trades that set's fold. Nothing in a fold's choice sees it.
Ablation: each component toggled from the full engine (marginal value of keeping it) and from the
base (user's rule) (marginal value of adding it). DSR deflates by every set and grid variant tried.

    python research/grid_optimize.py [datasets...]  -> results/grid_optimize.json, config/grid_rules.json
"""
from __future__ import annotations

import itertools
import json
import math
import multiprocessing as mp
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "research"))
from edge_search import EARN, dsr_sr0, psr  # noqa: E402
from grid_search import COSTS, PAIRS, Panel, summarize  # noqa: E402
from spreadgrid.anchored_grid import EngineParams, run_engine  # noqa: E402
from spreadgrid.beta_capture import capture_betas, trend_state  # noqa: E402

COMPS = ["pair", "regime", "bond", "atr", "reanchor", "tod", "earn", "tstop", "flip", "maker"]
LABEL = {"pair": "pair choice by live up/down beta + stability", "regime": "QQQ EMA trend confirmation",
         "bond": "TLT divergence filter", "atr": "ATR-scaled step/targets", "reanchor": "time re-anchor",
         "tod": "time-of-day filter", "earn": "earnings blackout", "tstop": "time-stop exit",
         "flip": "regime-flip exit", "maker": "maker limit fill on QQQ leg"}
BASE = {c: 0 for c in COMPS} | {"maker": 1}
FULL = {c: 1 for c in COMPS}
PCT_STEPS = {"1000T_long": (0.0025, 0.005, 0.01), "5m": (0.0025, 0.005, 0.01), "60m": (0.005, 0.01, 0.02),
             "daily": (0.01, 0.02, 0.04)}
RESET = {"1000T_long": 96, "5m": 78, "60m": 35, "daily": 63}
HOLD = {"1000T_long": 48, "5m": 78, "60m": 35, "daily": 21}
PRIOR_TRIALS = 35          # grid variants already tried in grid_search.py on the same data


class Ctx:
    """Masks and selections per dataset, computed once in the parent before forking."""

    def __init__(self, D: Panel):
        self.D = D
        bw = D.beta_win[0]
        self.qt = trend_state(D.q, 8, 89, 0.001, 2).to_numpy()
        self.bt = trend_state(D.bond, 8, 89, 0.001, 2).to_numpy()
        dq = np.abs(np.diff(D.Q, prepend=D.Q[0]))
        self.atr = pd.Series(dq).ewm(span=20, min_periods=10).mean().bfill().to_numpy()
        pre = D.idx < D.oos_start
        med = float(np.nanmedian(self.atr[pre] / D.Q[pre]))
        self.atr_k = [round(s / med, 2) for s in PCT_STEPS[D.name]]
        if D.name == "daily":
            self.tod = np.ones(D.n, bool)
        else:
            et = D.idx.tz_convert("America/New_York")
            hr = et.hour + et.minute / 60
            self.tod = np.asarray((hr >= 9.75) & (hr < 15.5) & (et.day_of_week < 5))
        cols = [c for c in PAIRS if c in D.cols]
        self.ix = np.array([D.cols.index(c) for c in cols])
        dates = D.idx.tz_convert("America/New_York").normalize().tz_localize(None) if D.idx.tz is not None \
            else D.idx.normalize()
        self.earn = np.zeros((D.n, len(cols)), bool)
        for k, c in enumerate(cols):
            for d in EARN.get(c, []):
                d0 = pd.Timestamp(d)
                self.earn[:, k] |= np.asarray((dates >= d0 - pd.Timedelta(days=1)) & (dates <= d0 + pd.Timedelta(days=1)))
        b = capture_betas(D.S[cols], D.q, bw)
        Px = D.S[cols].to_numpy(float)
        beta = b["beta"].to_numpy()
        rstd = pd.DataFrame(beta).rolling(bw, min_periods=bw // 3).std().to_numpy() / np.abs(beta)
        with np.errstate(invalid="ignore"):
            stable = rstd <= np.nanmedian(rstd, 1, keepdims=True)
            ok = (b["corr"].to_numpy() >= 0.4) & stable
            self.su = np.where(ok, b["beta_up"].to_numpy() * Px - D.Q[:, None], np.nan)
            self.sd = np.where(ok, b["beta_dn"].to_numpy() * Px - D.Q[:, None], np.nan)
        self.cols = cols
        self.mu = D.cols.index("MU") if "MU" in D.cols else self.ix[0]
        self._c: dict = {}

    def arrays(self, f: dict):
        key = tuple(f[c] for c in ("pair", "regime", "bond", "tod", "earn"))
        if key in self._c:
            return self._c[key]
        D, n = self.D, self.D.n
        if f["pair"]:
            su, sd = self.su.copy(), self.sd.copy()
            if f["earn"]:
                su[self.earn] = np.nan; sd[self.earn] = np.nan
            def pick(a):
                a = np.where(a > 0, a, np.nan)
                good = np.isfinite(a).any(1)
                return np.where(good, self.ix[np.nanargmax(np.where(np.isfinite(a), a, -1e18), 1)], -1)
            on, off = pick(su), pick(sd)
        else:
            on = np.full(n, self.mu)
            if f["earn"] and "MU" in self.cols:
                on = np.where(self.earn[:, self.cols.index("MU")], -1, on)
            off = on.copy()
        aon, aoff = np.ones(n, bool), np.ones(n, bool)
        if f["regime"]:
            aon &= self.qt > 0; aoff &= self.qt < 0
        if f["bond"]:
            aon &= self.bt < 0; aoff &= self.bt > 0
        if f["tod"]:
            aon &= self.tod; aoff &= self.tod
        self._c[key] = (on, off, aon, aoff, self.qt < 0, self.qt > 0)
        return self._c[key]

    def combos(self, f: dict):
        steps = [dict(atr_k=k) for k in self.atr_k] if f["atr"] else [dict(step_pct=s) for s in PCT_STEPS[self.D.name]]
        out = []
        for st, tx, K, sx in itertools.product(steps, (0.5, 1.0, 2.0), (2, 4, 8), (0.0, 2.0)):
            for R in ([0, RESET[self.D.name]] if f["reanchor"] else [0]):
                out.append(dict(st, target_x=tx, max_levels=K, stop_x=sx * tx, reset_bars=R,
                                time_stop=HOLD[self.D.name] if f["tstop"] else 0, flip_exit=bool(f["flip"]),
                                maker=bool(f["maker"])))
        return out

    def sim(self, f, c, window=None):
        on, off, aon, aoff, fon, foff = self.arrays(f)
        p = EngineParams(**c)
        return run_engine(self.D.P, self.D.Q, on, off, aon, aoff, fon, foff, self.atr, p, COSTS, self.D.bpy, window=window)


_G: dict = {}


def _ev(args):
    i, c = args
    pnl, T = _G["X"].sim(_G["f"], c)
    return i, pnl, len(T)


def walk_forward(X: Ctx, f: dict):
    """Inner layer: per fold, best combo on all earlier data, traded on the fold with a fresh grid."""
    D = X.D
    combos = X.combos(f)
    X.arrays(f)
    _G["X"], _G["f"] = X, f
    M = np.zeros((len(combos), D.n)); ntr = np.zeros(len(combos))
    with mp.get_context("fork").Pool(8) as pool:
        for i, pnl, nt in pool.imap_unordered(_ev, list(enumerate(combos)), chunksize=4):
            M[i], ntr[i] = pnl, nt
    oos = np.zeros(D.n); trades = []; picks = []; fold_pnl = []
    for a, b in D.folds:
        tr = D.idx < a
        ai, bi = int(np.searchsorted(D.idx, a)), int(np.searchsorted(D.idx, b))
        if tr.sum() < 20 or ai >= D.n - 1:
            fold_pnl.append(None); continue
        mu, sd = M[:, tr].mean(1), M[:, tr].std(1)
        sh = np.where((sd > 0) & (ntr >= 5), mu / np.where(sd > 0, sd, 1), np.nan)
        if not np.isfinite(sh).any():
            fold_pnl.append(None); continue
        j = int(np.nanargmax(sh))
        pnl, T = X.sim(f, combos[j], window=(ai, min(bi, D.n - 1)))
        oos += pnl
        if len(T):
            trades.append(T)
        picks.append({"test": [str(a)[:10], str(b)[:10]], "params": combos[j]})
        fold_pnl.append(pnl)
    T = np.vstack(trades) if trades else np.zeros((0, 8))
    return oos, T, picks, fold_pnl, len(combos)


def fname(f):
    on = [c for c in COMPS if f[c]]
    if f == BASE:
        return "base: user's rule (QQQ/MU, fixed % step, maker)"
    if f == FULL:
        return "full engine (all components)"
    return "+".join(on) or "none"


def flag_sets():
    S = {"base": dict(BASE), "full": dict(FULL)}
    for c in COMPS:
        S[f"base {'-' if BASE[c] else '+'} {c}"] = dict(BASE, **{c: 1 - BASE[c]})
        S[f"full - {c}"] = dict(FULL, **{c: 0})
    return S


def sharpe(x, ann):
    x = np.asarray(x, float)
    return float(x.mean() / x.std() * math.sqrt(ann)) if len(x) > 2 and x.std() > 0 else float("nan")


def nested(D: Panel, runs: dict, min_prior: int = 2):
    """Outer layer: at each fold, trade the component set with the best OOS Sharpe on earlier folds."""
    nf = len(D.folds)
    oos = np.zeros(D.n); picks = []
    day = lambda pnl, a, b: pd.Series(pnl[a:b], index=D.idx[a:b]).groupby(D.idx[a:b].date).sum().to_numpy()
    for k, (a, b) in enumerate(D.folds):
        ai = int(np.searchsorted(D.idx, a))
        if k < min_prior or ai >= D.n - 1:
            continue
        best, bs = None, -1e18
        for name, r in runs.items():
            hist = [r["fold_pnl"][i] for i in range(k) if r["fold_pnl"][i] is not None]
            if len(hist) < min_prior:
                continue
            pnl = np.sum(hist, 0)
            a0 = int(np.searchsorted(D.idx, D.folds[0][0]))
            s = sharpe(day(pnl, a0, ai), D.ann)
            if s == s and s > bs:
                best, bs = name, s
        if best is None:
            continue
        fp = runs[best]["fold_pnl"][k]
        if fp is not None:
            oos += fp
        picks.append({"test": [str(a)[:10], str(b)[:10]], "set": best, "prior_oos_sharpe": round(bs, 2)})
    return oos, picks


def main(names):
    path = ROOT / "results/grid_optimize.json"
    out = json.load(open(path)) if path.exists() else {}
    for name in names:
        t0 = time.time()
        D = Panel(name)
        X = Ctx(D)
        print(f"[{name}] folds={len(D.folds)} oos={D.oos_start} atr_k={X.atr_k}", file=sys.stderr)
        runs = {}
        for key, f in flag_sets().items():
            oos, T, picks, fold_pnl, nc = walk_forward(X, f)
            s = summarize(D, oos, T, picks, nc)
            s["flags"] = f; s["fold_pnl"] = fold_pnl
            runs[key] = s
            print(f"  {key:16s} sh={s['sharpe']:6.2f} CI{[round(x, 1) for x in s['sharpe_ci95']]} pnl=${s['pnl']:8.0f} "
                  f"tr={s['trades']:5d} win={s['win_rate']:.2f} t={s['trade_t']:5.2f} on/off "
                  f"${s['pnl_risk_on_pairs']:.0f}/${s['pnl_risk_off_pairs']:.0f} ({time.time() - t0:.0f}s)", file=sys.stderr)
        # joint optimization: greedy forward selection from the base on the OOS record; a component is
        # added only if it raises OOS Sharpe AND its DSR (deflated by every set tried so far) does not drop
        cur, cur_k = dict(BASE), "base"
        path_ = []
        while True:
            best = None
            for c in COMPS:
                f = dict(cur, **{c: 1 - cur[c]})
                k = "greedy:" + ",".join(f"{x}" for x in COMPS if f[x])
                if k not in runs and f not in [r["flags"] for r in runs.values()]:
                    oos, T, picks, fold_pnl, nc = walk_forward(X, f)
                    s = summarize(D, oos, T, picks, nc); s["flags"] = f; s["fold_pnl"] = fold_pnl
                    runs[k] = s
                k = next(kk for kk, r in runs.items() if r["flags"] == f)
                r = runs[k]
                sr0_now = dsr_sr0([q["sr_daily"] for q in runs.values() if q["sr_daily"] == q["sr_daily"]], len(runs) + PRIOR_TRIALS)
                if r["sharpe"] > runs[cur_k]["sharpe"] + 0.05 and psr(r["_d"], sr0_now) >= psr(runs[cur_k]["_d"], sr0_now):
                    if best is None or r["sharpe"] > runs[best[1]]["sharpe"]:
                        best = (c, k)
            if best is None:
                break
            cur, cur_k = runs[best[1]]["flags"], best[1]
            path_.append({"toggle": best[0], "set": cur_k, "sharpe": runs[cur_k]["sharpe"], "pnl": runs[cur_k]["pnl"]})
            print(f"  greedy toggles {best[0]} -> {cur_k} sh={runs[cur_k]['sharpe']:.2f} pnl=${runs[cur_k]['pnl']:.0f}", file=sys.stderr)
        greedy_key = cur_k
        # the nested engine: component set chosen per fold from earlier folds only, among the
        # pre-declared ablation sets (not the greedy path, which saw every fold)
        noos, npicks = nested(D, {k: r for k, r in runs.items() if not k.startswith("greedy:")})
        D2 = D
        a2 = D.folds[2][0] if len(D.folds) > 2 else D.oos_start
        old = D.oos_start
        D.oos_start = a2
        ns = summarize(D, noos, np.zeros((0, 8)), [], len(runs))
        ns["picks"] = npicks
        # same span for comparison
        span = {k: float(r_pnl[D.idx >= a2].sum()) for k, r_pnl in
                ((k, np.sum([p for p in r["fold_pnl"] if p is not None], 0) if any(p is not None for p in r["fold_pnl"]) else np.zeros(D.n))
                 for k, r in runs.items())}
        D.oos_start = old
        trials = len(runs) + PRIOR_TRIALS
        srs = [r["sr_daily"] for r in runs.values() if r["sr_daily"] == r["sr_daily"]]
        sr0 = dsr_sr0(srs, trials)
        for k, r in runs.items():
            d = r.pop("_d")
            r["dsr"] = psr(d, sr0)
            r["fold_pnl"] = [None if p is None else float(p.sum()) for p in r["fold_pnl"]]
        ns["dsr"] = psr(ns.pop("_d"), sr0)
        # ablation: marginal OOS contribution of each component
        abl = []
        for c in COMPS:
            fr, fm = runs["full"], runs[f"full - {c}"]
            bk = f"base {'-' if BASE[c] else '+'} {c}"
            br, bt = runs["base"], runs[bk]
            sgn = 1 if not BASE[c] else -1          # maker is ON in the base: toggling removes it
            abl.append({"component": c, "label": LABEL[c],
                        "keep_in_full_d_sharpe": fr["sharpe"] - fm["sharpe"], "keep_in_full_d_pnl": fr["pnl"] - fm["pnl"],
                        "add_to_base_d_sharpe": sgn * (bt["sharpe"] - br["sharpe"]),
                        "add_to_base_d_pnl": sgn * (bt["pnl"] - br["pnl"]),
                        "dsr_with": (bt if sgn > 0 else br)["dsr"], "dsr_without": (br if sgn > 0 else bt)["dsr"]})
        for a in abl:
            a["kept"] = bool(a["keep_in_full_d_sharpe"] > 0 and a["add_to_base_d_sharpe"] > 0)
        g = runs[greedy_key]
        print(f"  GREEDY {greedy_key} sh={g['sharpe']:.2f} pnl=${g['pnl']:.0f} dsr={g['dsr']:.2f} last={g['last_pick']}", file=sys.stderr)
        print(f"  NESTED engine  sh={ns['sharpe']:6.2f} CI{[round(x, 1) for x in ns['sharpe_ci95']]} pnl=${ns['pnl']:8.0f} "
              f"dsr={ns['dsr']:.2f} picks={[p['set'] for p in npicks]}", file=sys.stderr)
        for a in abl:
            print(f"   {a['component']:9s} keep dSh={a['keep_in_full_d_sharpe']:+6.2f} (${a['keep_in_full_d_pnl']:+7.0f})  "
                  f"add dSh={a['add_to_base_d_sharpe']:+6.2f} (${a['add_to_base_d_pnl']:+7.0f})  kept={a['kept']}", file=sys.stderr)
        out[name] = {"info": {"bars": D.n, "folds": len(D.folds), "oos_start": str(D.oos_start), "nested_from": str(a2),
                              "atr_k": X.atr_k, "trials_deflated": trials},
                     "sr0_deflated_daily": sr0, "runs": runs, "nested": ns, "span_pnl_from_nested_start": span,
                     "ablation": abl, "greedy": {"key": greedy_key, "path": path_, "flags": runs[greedy_key]["flags"],
                                                 "last_params": runs[greedy_key]["last_pick"]}}
        json.dump(out, open(path, "w"), indent=1, default=str)
    return out


if __name__ == "__main__":
    main(sys.argv[1:] or ["1000T_long", "5m", "60m", "daily"])
