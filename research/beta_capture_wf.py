"""Walk-forward study of the beta_capture strategy (the default live mode) vs the alternatives.

Datasets: daily closes 2010-2026 (data/universe/close_1d.csv), yfinance 60m (~3y) and 5m (60d)
(data/intraday/, refresh with research/fetch_intraday_panel.py). Costs: Hyperliquid perps (4.5 bps taker
+ 3 bps slippage per side, longs pay 6.5%/yr funding, shorts receive 3%/yr).

For every dataset and variant, every grid combo is simulated once over the whole sample (signals
are causal), then an expanding-window walk-forward picks, at each fold, the combo with the best
TRAIN Sharpe and splices its TEST-window P&L: the stitched OOS track never saw its own data.

    python research/beta_capture_wf.py          -> results/beta_capture.json, config/beta_capture_rules.json
"""
from __future__ import annotations

import itertools
import json
import multiprocessing as mp
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from spreadgrid.beta_capture import BCParams, Prepared, monthly, run, stats  # noqa: E402
from spreadgrid.vector import (Costs, Rules, Sizing, cap_open_pairs, rolling_spread, sharpe,  # noqa: E402
                               simulate, summary)

U = json.load(open(ROOT / "config/perp_universe.json"))
NOT_TRADED = {"QQQ", "TLT", "IEF", "SPY"} | set(U.get("watch_only", []))
COSTS = Costs.perps()
CAP = 100_000.0

VARIANTS = {
    "beta_capture (bond filter + risk-off reverse) DEFAULT": dict(bond_filter=True, reverse=True),
    "beta_capture, no bond filter (+ reverse)": dict(bond_filter=False, reverse=True),
    "beta_capture, bond filter, long side only": dict(bond_filter=True, reverse=False),
    "beta_capture, no bond filter, long side only": dict(bond_filter=False, reverse=False),
}

DATASETS = {
    "daily": dict(file="data/universe/close_1d.csv", bpy=252, start="2010-01-01",
                  grid=dict(fast=[3, 5, 10, 20], slow=[20, 50, 100, 200], thr=[0.0, 0.005, 0.01],
                            confirm=[1, 2, 3], top_k=[3, 5], stop=[0.0, 0.08], z_break=[0.0, 1.5],
                            beta_win=[63, 126]),
                  z_win=10, folds="Y", first_test="2013", zs_lookback=252),
    "60m": dict(file="data/intraday/close_60m.csv.gz", bpy=1764, start=None,
                grid=dict(fast=[3, 5, 8, 13], slow=[21, 34, 55, 89], thr=[0.0, 0.001, 0.002, 0.004],
                          confirm=[1, 2, 3], top_k=[3, 5], stop=[0.0, 0.03], z_break=[0.0, 1.5],
                          beta_win=[70, 140]),
                z_win=14, folds="Q", first_test="2024-07", zs_lookback=252),
    "5m": dict(file="data/intraday/close_5m.csv.gz", bpy=19656, start=None,
               grid=dict(fast=[3, 6, 12], slow=[24, 48, 96], thr=[0.0, 0.0005, 0.001, 0.002],
                         confirm=[1, 2, 3, 6], top_k=[3, 5], stop=[0.0, 0.02], z_break=[0.0, 1.5],
                         beta_win=[390, 780]),
               z_win=36, folds="W", first_test=None, zs_lookback=780),
}


def load(name: str):
    d = DATASETS[name]
    f = ROOT / d["file"]
    px = pd.read_csv(f, index_col=0, parse_dates=True)
    if d["start"]:
        px = px.loc[d["start"]:]
    px = px[px["QQQ"].notna()]
    q = px["QQQ"].astype(float)
    bond = px["TLT"].astype(float).ffill() if "TLT" in px else px["IEF"].astype(float).ffill()
    S = px[[c for c in px.columns if c not in NOT_TRADED and c in U["map"]]].ffill(limit=3)
    S = S.loc[:, S.notna().sum() > 50]
    return S, q, bond


def folds(idx: pd.DatetimeIndex, kind: str, first_test):
    days = pd.DatetimeIndex(sorted(set(idx.normalize())))
    if kind == "Y":
        yrs = sorted(set(idx.year))
        return [(pd.Timestamp(f"{y}-01-01", tz=idx.tz), pd.Timestamp(f"{y + 1}-01-01", tz=idx.tz))
                for y in yrs if y >= int(first_test)]
    if kind == "Q":
        start = pd.Timestamp(first_test, tz=idx.tz)
        out = []
        while start < idx[-1]:
            end = start + pd.DateOffset(months=3)
            out.append((start, end))
            start = end
        return out
    # weekly (5 sessions) after the first 25 sessions
    out = []
    for i in range(25, len(days), 5):
        a = days[i]
        b = days[i + 5] if i + 5 < len(days) else days[-1] + pd.Timedelta(days=1)
        out.append((a, b))
    return out


_G: dict = {}


def _eval(args):
    i, p = args
    r = run(_G["prep"][p.beta_win], p, COSTS, _G["bpy"])
    day = r.pnl.groupby(r.pnl.index.normalize()).sum()
    et = r.trades["entry"].to_numpy() if len(r.trades) else np.array([], dtype="datetime64[ns]")
    return i, day.to_numpy(), et


def daily(p: pd.Series) -> pd.Series:
    return p.groupby(p.index.normalize()).sum()


def wf_dataset(name: str, out: dict):
    t0 = time.time()
    d = DATASETS[name]
    S, q, bond = load(name)
    bpy = d["bpy"]
    preps = {w: Prepared(S, q, bond, w, d["z_win"]) for w in d["grid"]["beta_win"]}
    _G.update(prep=preps, bpy=bpy)
    keys = list(d["grid"])
    combos = [dict(zip(keys, v)) for v in itertools.product(*d["grid"].values())]
    combos = [c for c in combos if c["slow"] >= 2 * c["fast"]]
    days = daily(pd.Series(0.0, index=S.index)).index
    F = folds(S.index, d["folds"], d["first_test"])
    res = {"bars": len(S), "tickers": S.shape[1], "start": str(S.index[0]), "end": str(S.index[-1]),
           "combos": len(combos), "folds": len(F), "variants": {}}
    print(f"[{name}] {S.shape} combos={len(combos)} folds={len(F)}", file=sys.stderr)
    ctx = mp.get_context("fork")
    for vname, vk in VARIANTS.items():
        vres = {}
        for tune_sz in ("notional", "shares_scaled"):
            plist = [BCParams(**c, **vk, z_win=d["z_win"], sizing=tune_sz) for c in combos]
            M = np.zeros((len(plist), len(days)))
            ntr = np.zeros(len(plist))
            with ctx.Pool(8) as pool:
                for i, arr, et in pool.imap_unordered(_eval, list(enumerate(plist)), chunksize=16):
                    M[i] = arr
                    ntr[i] = len(et)
            Md = pd.DataFrame(M.T, index=days)
            sh_all = np.array([sharpe(Md[i]) for i in range(len(plist))])
            is_best = int(np.nanargmax(sh_all))
            picks, oos_parts = [], []
            for a, b in F:
                tr_mask = days < a
                if tr_mask.sum() < 15:
                    continue
                tr = Md[tr_mask]
                sd = tr.std()
                sh = (tr.mean() / sd.where(sd > 0)) * np.sqrt(252)
                sh[ntr < 5] = np.nan
                j = int(np.nanargmax(sh.to_numpy())) if sh.notna().any() else is_best
                picks.append({"test": [str(a.date()), str(b.date())], "params": combos[j],
                              "train_sharpe": round(float(sh.iloc[j]), 3)})
                oos_parts.append((a, b, j))
            evals = [tune_sz] + (["shares"] if tune_sz == "shares_scaled" else [])
            for sz in evals:
                series, trade_rows, fund = [], [], []
                for a, b, j in oos_parts:
                    p = replace(plist[j], sizing=sz)
                    r = run(preps[p.beta_win], p, COSTS, bpy)
                    m = (r.pnl.index >= a) & (r.pnl.index < b)
                    series.append(r.pnl[m])
                    fund.append(r.funding[m])
                    if len(r.trades):
                        trade_rows.append(r.trades[(r.trades["entry"] >= a) & (r.trades["entry"] < b)])
                pnl = pd.concat(series) if series else pd.Series(dtype=float)
                tr = pd.concat(trade_rows) if trade_rows else pd.DataFrame()
                fu = pd.concat(fund) if fund else pd.DataFrame()
                dd = daily(pnl)
                s_ = summary(dd, CAP, 252, trades=len(tr))
                s_["win_rate"] = float((tr["pnl"] > 0).mean()) if len(tr) else float("nan")
                if len(tr):
                    s_["long_trades"] = int((tr["side"] > 0).sum())
                    s_["short_trades"] = int((tr["side"] < 0).sum())
                    s_["pnl_long_side"] = float(tr.loc[tr["side"] > 0, "pnl"].sum())
                    s_["pnl_short_side"] = float(tr.loc[tr["side"] < 0, "pnl"].sum())
                    s_["avg_net_qqq_per_trade"] = float(tr["nq"].mean())
                    s_["avg_net_qqq_long_trades"] = float(tr.loc[tr["side"] > 0, "nq"].mean()) if (tr["side"] > 0).any() else 0.0
                    s_["avg_net_qqq_short_trades"] = float(tr.loc[tr["side"] < 0, "nq"].mean()) if (tr["side"] < 0).any() else 0.0
                    s_["exits"] = tr["reason"].value_counts().to_dict()
                    s_["top_names"] = tr["ticker"].value_counts().head(8).to_dict()
                if len(fu):
                    s_["funding_long_stock"] = float(fu["long_stock"].sum())
                    s_["funding_short_stock"] = float(fu["short_stock"].sum())
                    s_["funding_qqq"] = float(fu["qqq"].sum())
                s_["monthly_2026"] = monthly(dd, 2026)
                cs = dd.cumsum()
                if len(cs) > 200:
                    cs = cs.resample("W").last().dropna()
                s_["curve"] = [[str(k.date()), round(float(v), 2)] for k, v in cs.items()]
                vres[sz] = s_
            vres["picks" if tune_sz == "notional" else "picks_shares"] = picks
            vres["is_best" if tune_sz == "notional" else "is_best_shares"] = {
                "params": combos[is_best], "sharpe": round(float(sh_all[is_best]), 3),
                "pnl": round(float(Md[is_best].sum()), 0)}
        res["variants"][vname] = vres
        print(f"  {vname[:48]:48s} OOS $10k: sh={vres['notional']['sharpe']:.2f} pnl={vres['notional']['pnl']:.0f} "
              f"tr={vres['notional']['trades']} | 1:1sh-scaled sh={vres['shares_scaled']['sharpe']:.2f} "
              f"pnl={vres['shares_scaled']['pnl']:.0f} tr={vres['shares_scaled']['trades']} | IS {vres['is_best']['sharpe']:.2f} "
              f"({time.time() - t0:.0f}s)", file=sys.stderr)
    # baselines on the same dataset & OOS window
    oos_start = F[0][0]
    res["baselines"] = baselines(name, S, q, bond, bpy, oos_start)
    res["oos_start"] = str(oos_start.date())
    res["runtime_s"] = round(time.time() - t0, 1)
    out[name] = res


def baselines(name, S, q, bond, bpy, oos_start):
    d = DATASETS[name]
    out = {}
    costs = replace(COSTS, bars_per_year=bpy)
    # always-hold 1:1: long MU / short QQQ the whole OOS window
    side = pd.Series(np.where(S.index >= oos_start, 1.0, 0.0), index=S.index)
    prep5 = Prepared(S, q, bond, d["grid"]["beta_win"][-1], d["z_win"])
    names5 = []
    for sz in ("shares", "shares_scaled"):
        prep = Prepared(S[["MU"]], q, bond, d["grid"]["beta_win"][0], d["z_win"])
        p = BCParams(top_k=1, sizing=sz, min_corr=-1, min_capture=0, beta_lo=-99, beta_hi=99, min_dollar_beta=0)
        r = run(prep, p, COSTS, bpy, side_override=side)
        s = stats(r, bpy)
        s["monthly_2026"] = monthly(daily(r.pnl), 2026)
        out[f"always-hold MU long / QQQ short 1:1|{sz}"] = _slim(s)
        # always-hold top-5 upside-beta names (picked at the OOS start, held throughout)
        r5 = run(prep5, BCParams(top_k=5, sizing=sz), COSTS, bpy, side_override=side)
        s5 = stats(r5, bpy)
        s5["monthly_2026"] = monthly(daily(r5.pnl), 2026)
        s5["names"] = names5 = sorted(r5.trades["ticker"].unique().tolist()) if len(r5.trades) else names5
        out[f"always-hold top-5 upside-beta / QQQ short 1:1|{sz}"] = _slim(s5)
    # $10k per leg, re-balanced every bar (a buy-and-hold of the hedged spread, no price drift in size)
    if not names5:
        r5 = run(prep5, BCParams(top_k=5, sizing="notional"), COSTS, bpy, side_override=side)
        names5 = sorted(r5.trades["ticker"].unique().tolist()) if len(r5.trades) else []
    rq = q.pct_change(fill_method=None)
    for lab, cols in (("always-hold MU long / QQQ short 1:1", ["MU"]),
                      ("always-hold top-5 upside-beta / QQQ short 1:1", names5)):
        if not cols:
            continue
        r = S[cols].pct_change(fill_method=None).sub(rq, axis=0).fillna(0.0)
        pnl = (10_000 * r).sum(axis=1) - len(cols) * 10_000 * (COSTS.funding_long_annual - COSTS.funding_short_annual) / bpy
        pnl = pnl[pnl.index >= oos_start]
        pnl.iloc[0] -= len(cols) * 2 * 10_000 * (COSTS.slippage_bps + COSTS.fee_bps) / 1e4
        s = summary(daily(pnl), CAP, 252, trades=len(cols))
        s["win_rate"] = float("nan")
        s["monthly_2026"] = monthly(daily(pnl), 2026)
        out[f"{lab}|notional"] = _slim(s)
    # z-score two-sided and one-sided momentum (fixed published spec, lookback in bars) on the
    # universe (cap 5 pairs) and MU alone
    L = d["zs_lookback"]
    specs = {"two-sided z-score (+-1 in, +-0.5 out)": Rules(mode="momentum", side="both", entry_z=1.0, exit_z=0.5,
                                                         lookback=L, beta_min=0.3, beta_max=5.0),
             "one-sided momentum (previous)": Rules(mode="momentum", side="long", entry_z=1.0, exit_z=0.5,
                                                    lookback=L, beta_min=0.3, beta_max=5.0)}
    sigs = {t: rolling_spread(S[t].dropna(), q, lookback=L) for t in S.columns}
    for lab, rules in specs.items():
        nsh = max(1, int(round(10_000 / float(q[q.index >= oos_start].iloc[0]))))
        for sz in (("shares", "notional") if d["folds"] == "Y" else ("shares", "shares_scaled", "notional")):
            u = nsh if sz == "shares_scaled" else 1
            sizing = Sizing(method="shares" if sz != "notional" else "notional", unit_shares=u, hedge_shares=u,
                            unit_notional=10_000)
            raw = {t: simulate(sg, rules, sizing, costs)["signal"] for t, sg in sigs.items()}
            capd = cap_open_pairs(raw, 5, {t: sg.z for t, sg in sigs.items()})
            tot, ntr, wins = None, 0, 0
            for t, sg in sigs.items():
                r = simulate(sg, rules, sizing, costs, signal=capd[t].reindex(sg.index).fillna(0.0))
                pn = r["pnl"]
                tot = pn if tot is None else tot.add(pn, fill_value=0.0)
                tr = r["trades"]
                if len(tr):
                    tr = tr[pd.to_datetime(tr["entry"]) >= oos_start] if "entry" in tr else tr
                    ntr += len(tr)
                    wins += int((tr["pnl"] > 0).sum())
            tot = tot[tot.index >= oos_start]
            s = summary(daily(tot), CAP, 252, trades=ntr)
            s["win_rate"] = wins / ntr if ntr else float("nan")
            s["monthly_2026"] = monthly(daily(tot), 2026)
            out[f"{lab} universe cap 5|{sz}"] = _slim(s)
    return out


def _slim(s):
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in s.items() if k not in ("yearly",)}


def live_rules(out: dict) -> dict:
    """Live parameters for the DEFAULT variant: the latest 5-minute walk-forward pick (trained on
    all 5m data; 5m bars are what the live engine builds, so confirmation is minutes, not hours).
    The 60m pick is stored alongside for reference. Share sizing (1:1) picks."""
    dflt = next(iter(VARIANTS))
    pk5 = out["5m"]["variants"][dflt]["picks_shares"][-1]["params"]
    pk60 = out["60m"]["variants"][dflt]["picks_shares"][-1]["params"]
    p = BCParams(**pk5, **VARIANTS[dflt], sizing="shares", unit_shares=1)
    p.z_win = DATASETS["5m"]["z_win"]
    return {"strategy": "beta_capture", "bar_seconds": 300, "dataset": "5m",
            "bond_proxy": "TLT -> xyz:TLT Hyperliquid perp (live); TLT/IEF Yahoo bars for history",
            "confirm_seconds": int(300 * p.confirm), "params": p.to_dict(),
            "oos": {k: {sz: {m: out[k]["variants"][dflt][sz][m] for m in ("sharpe", "pnl", "max_dd_usd", "trades", "win_rate")}
                        for sz in ("shares_scaled", "notional")} for k in ("5m", "60m", "daily") if k in out},
            "pick_60m": pk60,
            "warning": "OOS evidence for the default (bond filter + risk-off reverse) is NEGATIVE on intraday data; "
                       "see results/beta_capture.json and README."}


if __name__ == "__main__":
    which = sys.argv[1:] or list(DATASETS)
    path = ROOT / "results/beta_capture.json"
    out = json.load(open(path)) if path.exists() else {}
    for name in which:
        wf_dataset(name, out)
        json.dump(out, open(path, "w"), indent=1, default=str)
    if "--no-baselines" in sys.argv:
        pass
    if all(k in out for k in ("60m", "5m")):
        lr = live_rules(out)
        json.dump(lr, open(ROOT / "config/beta_capture_rules.json", "w"), indent=1)
        print("live rules:", json.dumps(lr)[:400], file=sys.stderr)
