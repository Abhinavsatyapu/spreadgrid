"""Published pairs / stat-arb rule sets vs the current rules, on the whole daily universe, with
walk-forward (out-of-sample) parameter selection. Writes results/baselines_walkforward.json + .md.

    python research/baselines_walkforward.py            # ~3-6 min on 8 cores

Families (published parameters first, then a small grid around them for walk-forward):
  CURRENT   rolling-OLS 252d spread, momentum, long-only, z>=+1 in / z<=+0.5 out  (this repo)
  GGR       Gatev, Goetzmann & Rouwenhorst (2006) distance method: normalised prices (beta=1),
            open at 2 sigma of the formation window, close at the crossing (0), 6-month horizon
  COINT     Engle-Granger (1987) / Vidyamurthy (2004): OLS hedge, trade only if the formation-window
            residual passes the ADF test (MacKinnon 5% = -3.37), open 2 sigma, close at 0
  OU_AL     Avellaneda & Lee (2010) s-score: 60d return regression, OU fit of cumulative residual,
            kappa > 252/30, open |s|>1.25, close long s>-0.5, close short s<0.75
  KALMAN    Chan (2013, "Algorithmic Trading" ch.3): Kalman hedge ratio, open when the forecast error
            exceeds 1 predicted std, close at 0
  HURST     OLS spread, enter only when Hurst(spread) < 0.5 (mean-reverting regime), 2 sigma / 0
  OU_HL     COINT + OU half-life time stop (close after 2x half-life; Chan 2013, arbitragelab docs)

Every rule set runs through the same simulator (vector.simulate: next-close fills, slippage,
commissions with minimum, borrow) and the same rolling gate (a ticker opens trades only if its own
rule P&L before that year has Sharpe >= 0.3). Walk-forward: for each test year Y, the parameter set
with the best gated-book Sharpe on all years before Y is used in Y. In-sample "best" = the set with
the best Sharpe over the whole test period (optimistic, for reference only).
"""
from __future__ import annotations

import itertools
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
import multiprocessing as mp
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from spreadgrid.vector import (EG_CRIT_5PCT, Costs, Rules, Sizing, add_diagnostics, ou_sscore,  # noqa: E402
                               rolling_gate_mask, rolling_spread, sharpe, simulate, summary)

ETFS = {"QQQ", "SMH", "SPY", "IEF", "XLK", "SOXX", "TLT", "XBI", "XLE", "EWJ", "EWT", "EWY", "EWZ"}
FOCUS = ["MU", "AMD", "NVDA", "WDC", "AMAT", "STX", "ASML"]
TEST_START, FIRST_TRAIN = 2010, 2004
COSTS = Costs.equities()


def families() -> dict[str, list[tuple[str, Rules, str]]]:
    """family -> [(signal key, rules, sizing method)], first entry = published parameters."""
    F = {}
    F["CURRENT"] = [("ols252", Rules(), "notional")] + [
        (f"ols{L}", Rules(mode="momentum", side=sd, entry_z=e, exit_z=x, confirm=c, lookback=L), "notional")
        for L, sd, e, x, c in itertools.product([126, 252], ["long", "both"], [0.75, 1.0, 1.5, 2.0],
                                                 [0.0, 0.25, 0.5], [1, 3]) if x < e]
    F["GGR"] = [("dist252", Rules(mode="reversion", side="both", entry_z=2.0, exit_z=0.0, max_hold=126,
                                  beta="distance"), "notional")] + [
        (f"dist{L}", Rules(mode="reversion", side="both", entry_z=e, exit_z=x, max_hold=h, lookback=L,
                           beta="distance"), "notional")
        for L, e, x, h in itertools.product([126, 252], [1.5, 2.0, 2.5], [0.0, 0.5], [63, 126])]
    F["COINT"] = [("ols252d", Rules(mode="reversion", side="both", entry_z=2.0, exit_z=0.0,
                                    adf_max=EG_CRIT_5PCT), "beta")] + [
        (f"ols{L}d", Rules(mode="reversion", side="both", entry_z=e, exit_z=x, lookback=L, adf_max=a), "beta")
        for L, e, x, a in itertools.product([126, 252], [1.5, 2.0, 2.5], [0.0, 0.5], [EG_CRIT_5PCT, -3.04])]
    F["OU_HL"] = [("ols252d", Rules(mode="reversion", side="both", entry_z=2.0, exit_z=0.0,
                                    adf_max=EG_CRIT_5PCT, hl_stop=2.0), "beta")] + [
        (f"ols{L}d", Rules(mode="reversion", side="both", entry_z=e, exit_z=x, lookback=L, adf_max=a,
                           hl_stop=k), "beta")
        for L, e, x, a, k in itertools.product([126, 252], [1.5, 2.0], [0.0, 0.5], [EG_CRIT_5PCT, -2.5], [1.0, 2.0, 3.0])]
    hl_al = math.log(2) * 30          # kappa > 252/30  <=>  half-life < 30*ln2 ~ 20.8 bars
    F["OU_AL"] = [("ou60", Rules(mode="reversion", side="both", entry_z=1.25, exit_z=0.5, exit_z_short=0.75,
                                 max_half_life=hl_al, lookback=60, beta="ou"), "beta")] + [
        (f"ou{W}", Rules(mode="reversion", side="both", entry_z=e, exit_z=x, exit_z_short=xs,
                         max_half_life=h, lookback=W, beta="ou"), "beta")
        for W, e, x, xs, h in itertools.product([40, 60, 90], [1.0, 1.25, 1.5, 2.0], [0.25, 0.5],
                                                [0.5, 0.75], [hl_al, 0.0])]
    F["KALMAN"] = [("kal4", Rules(mode="reversion", side="both", entry_z=1.0, exit_z=0.0, beta="kalman"), "beta")] + [
        (f"kal{d}", Rules(mode=m, side="both", entry_z=e, exit_z=x, beta="kalman"), "beta")
        for d, m, e, x in itertools.product([4, 5], ["reversion", "momentum"], [0.5, 1.0, 1.5, 2.0], [0.0, 0.5])
        if not (m == "momentum" and x >= e)]
    F["HURST"] = [("ols252d", Rules(mode="reversion", side="both", entry_z=2.0, exit_z=0.0, max_hurst=0.5), "beta")] + [
        (f"ols{L}d", Rules(mode="reversion", side="both", entry_z=e, exit_z=x, lookback=L, max_hurst=h), "beta")
        for L, e, x, h in itertools.product([126, 252], [1.5, 2.0], [0.0, 0.5], [0.4, 0.5])]
    for k in F:                                   # dedupe, keep order
        seen, out = set(), []
        for sk, r, sz in F[k]:
            key = (sk, r.key(), sz)
            if key not in seen:
                seen.add(key)
                out.append((sk, r, sz))
        F[k] = out
    return F


def build_signal(key: str, t: pd.Series, h: pd.Series) -> pd.DataFrame:
    if key.startswith("ou"):
        return ou_sscore(t, h, int(key[2:]))
    if key.startswith("kal"):
        return rolling_spread(t, h, 252, method="kalman", kalman_delta=10 ** -int(key[3:]))
    if key.startswith("dist"):
        return rolling_spread(t, h, int(key[4:]), method="distance")
    L = int(key[3:].rstrip("d"))
    s = rolling_spread(t, h, L)
    return add_diagnostics(s, window=L) if key.endswith("d") else s


_PX = None
_SIG: dict = {}


def _init(px):
    global _PX
    _PX = px


def _signals_for(ticker: str, keys: list[str]):
    out = {}
    for k in keys:
        out[k] = build_signal(k, _PX[ticker], _PX["QQQ"]).loc[str(FIRST_TRAIN - 3):]
    return ticker, out


def _eval_config(args):
    """One rule set over the whole universe -> (ungated per-ticker pnl, gated book pnl, trades)."""
    sk, rules, sz = args
    pnl = {}
    for t, sigs in _SIG.items():
        s = sigs.get(sk)
        if s is None or s.z.notna().sum() < 300:
            continue
        pnl[t] = simulate(s, rules, Sizing(sz, unit_notional=10_000), COSTS)["pnl"]
    P = pd.DataFrame(pnl).sort_index()
    mask = rolling_gate_mask(P)
    book, ntr, focus, open_pairs = 0.0, 0, {}, 0.0
    for t, sigs in _SIG.items():
        if t not in P:
            continue
        r = simulate(sigs[sk], rules, Sizing(sz, unit_notional=10_000), COSTS, allow=mask[t])
        book = book + r["pnl"].reindex(P.index).fillna(0.0)
        open_pairs = open_pairs + (r["signal"].reindex(P.index).fillna(0) != 0).astype(int)
        ntr += len(r["trades"])
        if t in FOCUS:
            focus[t] = P[t]
    return book, ntr, focus, open_pairs


def walk_forward(books: list[pd.Series], years: range, train_years: int = 0):
    """Stitch year Y from the config with the best Sharpe on years < Y (expanding window)."""
    oos, picks = [], {}
    for Y in years:
        lo = str(FIRST_TRAIN if not train_years else Y - train_years)
        scores = [sharpe(b.loc[lo:str(Y - 1)]) for b in books]
        scores = [s if s == s else -9 for s in scores]
        i = int(np.argmax(scores))
        picks[Y] = i
        oos.append(books[i].loc[str(Y)])
    return pd.concat(oos), picks


def deflated_sharpe(sr_ann: float, n_trials: int, T: int, sr_var_ann: float, skew=0.0, kurt=3.0) -> float:
    """Bailey & Lopez de Prado (2014): probability the best of n_trials is truly > 0."""
    from scipy.stats import norm
    if n_trials < 2 or not np.isfinite(sr_ann):
        return float("nan")
    sr, v = sr_ann / math.sqrt(252), sr_var_ann / 252
    emax = math.sqrt(v) * ((1 - 0.5772) * norm.ppf(1 - 1 / n_trials) + 0.5772 * norm.ppf(1 - 1 / (n_trials * math.e)))
    den = math.sqrt(max(1e-12, 1 - skew * sr + (kurt - 1) / 4 * sr * sr))
    return float(norm.cdf((sr - emax) * math.sqrt(T - 1) / den))


def main():
    t0 = time.time()
    px = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True).loc["2000":]
    uni = [c for c in px.columns if c not in ETFS and px[c].notna().sum() > 600]
    F = families()
    keys = sorted({sk for v in F.values() for sk, _, _ in v})
    global _SIG
    with ProcessPoolExecutor(os.cpu_count(), mp_context=mp.get_context("fork"), initializer=_init, initargs=(px,)) as ex:
        _SIG = dict(ex.map(_signals_for, uni, [keys] * len(uni)))
    t_sig = time.time() - t0
    print(f"signals: {len(uni)} tickers x {len(keys)} variants in {t_sig:.1f}s", flush=True)
    configs = [(fam, i, c) for fam, v in F.items() for i, c in enumerate(v)]
    with ProcessPoolExecutor(os.cpu_count(), mp_context=mp.get_context("fork")) as ex:      # fork: workers inherit _SIG
        res = list(ex.map(_eval_config, [c for _, _, c in configs], chunksize=4))
    t_eval = time.time() - t0 - t_sig
    print(f"{len(configs)} rule sets evaluated in {t_eval:.1f}s", flush=True)
    years = range(TEST_START, 2027)
    period = slice(str(TEST_START), None)
    out = {"universe": len(uni), "n_rule_sets": len(configs), "runtime_s": round(time.time() - t0, 1),
           "test_period": f"{TEST_START}-2026", "families": {}}
    all_books = [r[0].loc[str(FIRST_TRAIN):] for r in res]
    sr_all = [sharpe(b.loc[period]) for b in all_books]
    sr_var = float(np.nanvar(sr_all))
    for fam in F:
        idx = [k for k, (f, _, _) in enumerate(configs) if f == fam]
        books = [all_books[k] for k in idx]
        pub = res[idx[0]]
        srs = [sharpe(b.loc[period]) for b in books]
        best = int(np.nanargmax(srs))
        wf, picks = walk_forward(books, years)
        T = len(books[best].loc[period])
        mu_pub = pub[2].get("MU")
        fam_out = {
            "published": {"rules": configs[idx[0]][2][1].key(), "sizing": configs[idx[0]][2][2],
                          **summary(pub[0].loc[period], trades=pub[1]),
                          "max_pairs_open": int(pub[3].loc[period].max())},
            "in_sample_best": {"rules": configs[idx[best]][2][1].key(), **summary(books[best].loc[period], trades=res[idx[best]][1]),
                               "deflated_sharpe_prob": deflated_sharpe(srs[best], len(configs), T, sr_var)},
            "walk_forward_oos": {**summary(wf), "picks": {y: configs[idx[i]][2][1].key() for y, i in picks.items()}},
            "n_variants": len(idx),
            "focus_published_ungated": {t: summary(s.loc[period]) for t, s in pub[2].items()},
        }
        for k in ("yearly",):
            fam_out["focus_published_ungated"] = {t: {kk: vv for kk, vv in v.items() if kk != k}
                                                  for t, v in fam_out["focus_published_ungated"].items()}
        out["families"][fam] = fam_out
        print(f"{fam:8s} pub SR {fam_out['published']['sharpe']:.2f} P&L {fam_out['published']['pnl']:+.0f} | "
              f"IS-best SR {fam_out['in_sample_best']['sharpe']:.2f} | WF-OOS SR {fam_out['walk_forward_oos']['sharpe']:.2f} "
              f"P&L {fam_out['walk_forward_oos']['pnl']:+.0f} DD {fam_out['walk_forward_oos']['max_dd_usd']:.0f}", flush=True)
    wf_all, picks_all = walk_forward(all_books, years)
    out["global_walk_forward"] = {**summary(wf_all), "picks": {y: f"{configs[i][0]}: {configs[i][2][1].key()}" for y, i in picks_all.items()}}
    (ROOT / "results").mkdir(exist_ok=True)
    json.dump(out, open(ROOT / "results/baselines_walkforward.json", "w"), indent=1, default=str)
    # save the per-config gated books for the final-rule study
    pd.DataFrame({f"{f}|{c[1].key()}|{c[2]}": b for (f, _, c), b in zip(configs, all_books)}).to_parquet(
        ROOT / "results/_books.parquet") if _has_parquet() else None
    print(json.dumps(out["global_walk_forward"], indent=1, default=str)[:1500])
    print("total", round(time.time() - t0, 1), "s")


def _has_parquet():
    try:
        import pyarrow  # noqa: F401
        return True
    except Exception:
        return False


if __name__ == "__main__":
    main()
