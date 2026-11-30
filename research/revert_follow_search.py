"""User's revert design (2026-11-30, card t41s3): beta-capture QQQ grid that FOLLOWS the price like the
reference bot, fixed $ take-profit per pair, HOLD (no stop, no forced close), 1 share each leg.
Stocks only; bonds are never traded (TLT is a correlation readout and an optional entry filter).

  main        kind qqq: QQQ closes down through a resting level -> long 1 ticker / short 1 QQQ;
              up through a level -> short 1 ticker / long 1 QQQ; close both legs when the pair's
              gross P&L >= $target. 3 entries per side re-centred every bar, max 8 open pairs per side.
  comparison  kind spread: the same rules on the 1:1 spread ticker - QQQ.
  filter      kind qqq, new entries only while the trailing QQQ-TLT return correlation is < 0
              ("bonds moving opposite QQQ"), known at the bar (no look-ahead).
Sweep: 3 steps x 3 $ targets = 9 combos per series. Walk-forward (best in-sample Sharpe, >= 5 in-sample
round trips) and deflated Sharpe over all series. Positions still open at a fold's end are marked at the
close and reported as open/stuck P&L. Also a 24/7 run: one grid from the OOS start to today with the
pair's most-picked walk-forward params, never reset, to show mark-to-market risk of holding.

    python research/revert_follow_search.py -> results/revert_follow.json, results/revert_follow_pairs.csv,
                                               docs/revert_follow_report.md
"""
from __future__ import annotations

import itertools
import json
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
from edge_search import dsr_sr0, psr  # noqa: E402
from grid_search import COSTS, Panel  # noqa: E402
from revert_grid_search import EDGE, TICKERS, decompose, dollar_beta, metrics, sim, tlt_regimes, walk_forward  # noqa: E402
from spreadgrid.revert_grid import RevertParams  # noqa: E402

STEPS = {"1000T_long": (0.0025, 0.005, 0.01), "5m": (0.0025, 0.005, 0.01), "60m": (0.005, 0.01, 0.02),
         "daily": (0.01, 0.02, 0.04)}
TARGETS = {"1000T_long": (2.0, 4.0, 8.0), "5m": (2.0, 4.0, 8.0), "60m": (4.0, 8.0, 16.0), "daily": (8.0, 16.0, 32.0)}
K, ENTRIES = 8, 3


def combos(name, kind):
    return [RevertParams(kind=kind, zone="follow", step=s, target=t, max_levels=K, entries=ENTRIES)
            for s, t in itertools.product(STEPS[name], TARGETS[name])]


def bond_filter(D):
    rq = np.log(pd.Series(D.Q)).diff(); rb = np.log(pd.Series(D.bond.to_numpy(float))).diff()
    rc = rq.rolling(D.beta_win[0], min_periods=D.beta_win[0] // 2).corr(rb).shift(1)
    return (rc < 0).fillna(False).to_numpy(bool)


def leg_split(D, px, T, kind):
    """Per trade: stock-leg and QQQ-leg P&L (each net of its own taker fees; fills are at bar closes in
    follow mode, so this is exact except funding, reported separately as the remainder)."""
    if not len(T):
        z = np.zeros(0)
        return z, z, z
    et, xt = T[:, 0].astype(int), T[:, 1].astype(int)
    st = T[:, 2]; sq = -T[:, 2]                         # 1:1, kind qqq / spread: buy-low = long stock / short QQQ
    tk = (COSTS.fee_bps + COSTS.slippage_bps) * 1e-4
    stock = st * (px[xt] - px[et]) - tk * (px[et] + px[xt])
    qqq = sq * (D.Q[xt] - D.Q[et]) - tk * (D.Q[et] + D.Q[xt])
    return stock, qqq, T[:, 3] - stock - qqq


def leg_stats(D, px, T, kind):
    stock, qqq, fund = leg_split(D, px, T, kind)
    rs = T[:, 6] if len(T) else np.array([])
    r, o = rs == 1, rs == 4
    win = (stock > 0) & (stock > -qqq)
    return {"stock_leg_realized": float(stock[r].sum()), "qqq_leg_realized": float(qqq[r].sum()),
            "stock_leg_open": float(stock[o].sum()), "qqq_leg_open": float(qqq[o].sum()), "funding": float(fund.sum()),
            "share_stock_gain_gt_qqq_loss": float(win.mean()) if len(T) else float("nan"),
            "share_stock_leg_positive": float((stock > 0).mean()) if len(T) else float("nan")}


def report_row(D, px, kind, Bd, oos, T, no, gr, un):
    s = metrics(D, oos, T, no, gr, un)
    m = D.idx >= D.oos_start
    eq = np.cumsum(oos[m])
    bt, rv, cs = decompose(D, px, T, kind, Bd)
    rs = T[:, 6] if len(T) else np.array([])
    tp = T[:, 3] if len(T) else np.array([])
    tg = tp[rs == 1]
    s.update(closed_at_target=int((rs == 1).sum()), win_rate_closed=float((tg > 0).mean()) if len(tg) else float("nan"),
             net_realized=float(tg.sum()), open_stuck_pnl=float(tp[rs == 4].sum()) if len(tp) else 0.0,
             total=float(oos[m].sum()), max_dd_mtm=s["max_dd_usd"],
             beta_pnl=float(bt.sum()), revert_pnl=float(rv.sum()), cost_fill_funding_pnl=float(cs.sum()))
    s.update(leg_stats(D, px, T, kind))
    return s


def run_24_7(D, px, c: RevertParams, Bd, allow=None):
    a = int(np.searchsorted(D.idx, D.oos_start))
    ok = np.flatnonzero(np.isfinite(px[a:]))
    if not len(ok):
        return None
    a += int(ok[0])
    pnl, T, no, gr, un = sim(D, px, c, window=(a, D.n - 1), allow=allow)
    rs, tp = (T[:, 6], T[:, 3]) if len(T) else (np.array([]), np.array([]))
    eq = np.cumsum(pnl[a:]); dd = eq - np.maximum.accumulate(eq)
    bt, rv, cs = decompose(D, px, T, c.kind, Bd)
    tg = tp[rs == 1]
    return {"params": c.to_dict(), "start": str(D.idx[a])[:10], "end": str(D.idx[-1])[:10], "trades_closed": int(len(tg)),
            "win_rate_closed": float((tg > 0).mean()) if len(tg) else float("nan"), "net_realized": float(tg.sum()),
            "open_at_end": int((rs == 4).sum()), "open_pnl_at_end": float(tp[rs == 4].sum()), "total": float(pnl.sum()),
            "max_dd_mtm": float(dd.min()), "worst_open_pnl": float(un.min()), "max_open_pairs": int(no.max()),
            "max_gross_usd": float(gr.max()), "beta_pnl": float(bt.sum()), "revert_pnl": float(rv.sum()),
            "cost_fill_funding_pnl": float(cs.sum()), **leg_stats(D, px, T, c.kind)}


def main(names, tickers=None, tag="selected"):
    tickers = tickers or json.load(open(ROOT / "config/revert_selection.json"))["selected"]
    res, rows = {}, []
    for name in names:
        t0 = time.time()
        D = Panel(name)
        allow_b = bond_filter(D)
        reg = tlt_regimes(D)
        reg["bond_filter_on_share_oos"] = float(allow_b[D.idx >= D.oos_start].mean())
        reg["bonds_opposite_qqq_now"] = bool(reg["rolling_corr"]["now"] < 0)
        series, full = {}, {}
        for tk in tickers:
            if tk not in D.cols or np.isfinite(D.S[tk].to_numpy()[D.idx >= D.oos_start]).sum() < 50:
                continue
            px = D.P[:, D.cols.index(tk)]
            Bd, _ = dollar_beta(D, px, D.beta_win[0])
            for label, kind, allow in (("beta-capture QQQ grid", "qqq", None), ("spread grid", "spread", None),
                                       ("beta-capture QQQ grid + bond filter", "qqq", allow_b)):
                cs = combos(name, kind)
                oos, T, picks, no, gr, un = walk_forward(D, px, cs, allow=allow)
                s = report_row(D, px, kind, Bd, oos, T, no, gr, un)
                cnt = Counter((p["params"]["step"], p["params"]["target"]) for p in picks)
                best = cnt.most_common(1)[0][0] if cnt else (STEPS[name][1], TARGETS[name][1])
                s.update(pair=tk, variant=label, kind=kind, most_picked_step=best[0], most_picked_target=best[1],
                         last_pick=picks[-1]["params"] if picks else None, n_combos=len(cs))
                c = RevertParams(kind=kind, zone="follow", step=best[0], target=best[1], max_levels=K, entries=ENTRIES)
                s["run_24_7"] = run_24_7(D, px, c, Bd, allow)
                series[f"{tk}|{label}"] = s
            print(f"  [{name}] {tk} ({time.time() - t0:.0f}s)", file=sys.stderr)
        srs = [s["sr_daily"] for s in series.values() if s["sr_daily"] == s["sr_daily"]]
        sr0 = dsr_sr0(srs, max(2, len(series)))
        for k, s in series.items():
            d = s.pop("_d")
            s["dsr"] = psr(d, sr0)
            s["edge"] = bool(s["dsr"] == s["dsr"] and s["dsr"] >= EDGE["dsr"] and s["trades"] >= EDGE["trades"] and s["days"] >= EDGE["days"])
            r = {"dataset": name, **{kk: v for kk, v in s.items() if kk not in ("picks", "sharpe_ci95", "last_pick", "run_24_7")}}
            r.update({f"h24_{kk}": v for kk, v in (s["run_24_7"] or {}).items() if kk != "params"})
            rows.append(r)
        res[name] = {"info": {"bars": D.n, "oos_start": str(D.oos_start)[:10], "end": str(D.idx[-1])[:10], "folds": len(D.folds)},
                     "n_series": len(series), "n_combos_tested": sum(s["n_combos"] for s in series.values()),
                     "sr0_deflated_daily": sr0, "series": series, "tlt_readout": reg}
        print(f"[{name}] {len(series)} series ({time.time() - t0:.0f}s)", file=sys.stderr)
    json.dump(res, open(ROOT / f"results/revert_follow_{tag}.json", "w"), indent=1, default=str)
    df = pd.DataFrame(rows); df.to_csv(ROOT / f"results/revert_follow_{tag}_pairs.csv", index=False)
    write_report(res, df, tag, tickers)


def _md(df):
    return "```\n" + df.to_string(index=False) + "\n```"


def write_report(res, df, tag, tickers):
    L = [f"# Revert grid, user's design: follow the price, $ target per pair, hold (no stop), 1:1, stocks only - set '{tag}'\n",
         f"Tickers: {', '.join(tickers)}" + (" (high-beta selection, research/beta_rank.py / config/revert_selection.json)" if tag == "selected" else "") + "\n",
         "Bonds are not traded. Edge bar: DSR >= 0.95, >= 30 trades, >= 20 days. "
         f"Series passing: **{int(df.edge.sum())}** of {len(df)}.\n",
         "**Holding with no exit means the mark-to-market drawdown and the open (stuck) P&L are the key risk:** "
         "the realized column only counts pairs that reached their target.\n"]
    for ds, v in res.items():
        L.append(f"- {ds}: OOS {v['info']['oos_start']} -> {v['info']['end']}, {v['n_series']} series, "
                 f"{v['n_combos_tested']} combos, max DSR {df[df.dataset == ds].dsr.max():.3f}")
    L.append("\n## Totals by variant (walk-forward OOS, sum over pairs)\n")
    g = df.groupby(["dataset", "variant"]).agg(trades=("trades", "sum"), net_realized=("net_realized", "sum"),
                                               open_stuck=("open_stuck_pnl", "sum"), total=("total", "sum"),
                                               beta=("beta_pnl", "sum"), revert=("revert_pnl", "sum"),
                                               costs=("cost_fill_funding_pnl", "sum"), max_dsr=("dsr", "max")).round(0).reset_index()
    L.append(_md(g))
    L.append("\n## Stock leg vs QQQ leg (walk-forward OOS; each leg net of its own fees)\n")
    L.append(_md(df[["dataset", "variant", "pair", "stock_leg_realized", "qqq_leg_realized", "stock_leg_open", "qqq_leg_open", "funding",
                     "share_stock_gain_gt_qqq_loss", "share_stock_leg_positive"]].round(2)))
    cols = ["pair", "trades", "win_rate", "profit_factor", "net_realized", "open_stuck_pnl", "total", "max_dd_mtm",
            "worst_open_pnl", "max_open_pairs", "beta_pnl", "revert_pnl", "cost_fill_funding_pnl", "sharpe", "dsr",
            "most_picked_step", "most_picked_target"]
    for ds in res:
        for var in df.variant.unique():
            L.append(f"\n### {ds} / {var} (walk-forward OOS)\n")
            L.append(_md(df[(df.dataset == ds) & (df.variant == var)][cols].round(2)))
    L.append("\n## 24/7 run (one grid from OOS start to today, most-picked params, never reset)\n")
    h = ["dataset", "variant", "pair", "h24_trades_closed", "h24_win_rate_closed", "h24_net_realized", "h24_open_at_end",
         "h24_open_pnl_at_end", "h24_total", "h24_max_dd_mtm", "h24_worst_open_pnl", "h24_max_open_pairs"]
    L.append(_md(df[df.variant != "spread grid"][h].round(2)))
    L.append("\n## TLT readout (analysis only, never traded)\n")
    rr = []
    for ds, v in res.items():
        t = v["tlt_readout"]
        rr.append(dict(dataset=ds, corr_all=t["all"]["corr"], corr_oos=t["oos"]["corr"], corr_qqq_down=t["qqq_downtrend"]["corr"],
                       corr_2022=(t["by_year"].get(2022) or t["by_year"].get("2022") or {}).get("corr", np.nan),
                       rolling_now=t["rolling_corr"]["now"], rolling_share_neg=t["rolling_corr"]["share_negative"],
                       filter_on_share_oos=t["bond_filter_on_share_oos"], bonds_opposite_qqq_now=t["bonds_opposite_qqq_now"]))
    L.append(_md(pd.DataFrame(rr).round(3)))
    (ROOT / f"docs/revert_follow_report_{tag}.md").write_text("\n".join(L))


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "--previous10":
        main(["60m", "1000T_long", "5m", "daily"], TICKERS, "previous10")
    else:
        main(args or ["60m", "1000T_long", "5m", "daily"])
