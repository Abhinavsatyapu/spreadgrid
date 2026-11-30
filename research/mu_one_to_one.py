"""MU/QQQ (and a few gated tickers) under every reference rule set, with the user's default sizing
of 1 share of the stock vs 1 share of QQQ, plus $10k-per-leg for comparison.

    python research/mu_one_to_one.py   -> results/mu_one_to_one.json

For each ticker x family: published parameters (no fitting) and a per-ticker walk-forward over the
family's grid (params for year Y chosen on that ticker's years < Y). Same equity costs everywhere
(5 bp slippage, $0.005/share with $1 minimum per order, 0.5%/yr borrow); a perp-cost run
(4.5 bp fee + 3 bp slippage, funding 6.5% paid on longs / 3% received on shorts) for MU.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import baselines_walkforward as B  # noqa: E402
from spreadgrid.vector import Costs, Sizing, sharpe, simulate, summary  # noqa: E402

TICKERS = ["MU", "AMD", "NVDA", "WDC", "AMAT"]
PERIOD = "2010"


def wf(books, years):
    out = []
    for Y in years:
        sc = [sharpe(b.loc[str(B.FIRST_TRAIN):str(Y - 1)]) for b in books]
        sc = [s if s == s else -9 for s in sc]
        out.append(books[int(np.argmax(sc))].loc[str(Y):str(Y)])
    return pd.concat(out)


def short(s, trades=None):
    return {"sharpe": round(s["sharpe"], 2) if s["sharpe"] == s["sharpe"] else None, "pnl": round(s["pnl"], 0),
            "max_dd_usd": round(s["max_dd_usd"], 0), **({"trades": trades} if trades is not None else {})}


def main():
    px = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True).loc["2000":]
    fams = B.families()
    years = range(B.TEST_START, 2027)
    out = {"period": f"{PERIOD}-2026", "sizing_default": "1 share stock : 1 share QQQ", "results": {}}
    for t in TICKERS:
        sigs = {}
        out["results"][t] = {}
        for fam, variants in fams.items():
            row = {}
            for label, siz in (("shares_1to1", Sizing("shares", 1, 1)), ("usd_10k", None)):
                books, ntr = [], []
                for sk, rules, sz in variants:
                    if sk not in sigs:
                        sigs[sk] = B.build_signal(sk, px[t], px["QQQ"]).loc[str(B.FIRST_TRAIN - 3):]
                    r = simulate(sigs[sk], rules, siz or Sizing(sz, unit_notional=10_000), Costs.equities())
                    books.append(r["pnl"])
                    ntr.append(int((r["trades"].opened >= PERIOD).sum()) if len(r["trades"]) else 0)
                row[label] = {"published": short(summary(books[0].loc[PERIOD:]), ntr[0]),
                              "walk_forward_oos": short(summary(wf(books, years)))}
            out["results"][t][fam] = row
        print(t, {f: (v["shares_1to1"]["published"]["pnl"], v["shares_1to1"]["published"]["sharpe"],
                      v["shares_1to1"]["walk_forward_oos"]["sharpe"]) for f, v in out["results"][t].items()}, flush=True)
    # MU, live rules, 1:1 shares on perp costs and static 1:1 hold for reference
    sk, rules, _ = fams["CURRENT"][0]
    s = B.build_signal(sk, px["MU"], px["QQQ"])
    r = simulate(s, rules, Sizing("shares", 1, 1), Costs.perps())
    out["MU_current_rules_1to1_perp_costs"] = {**short(summary(r["pnl"].loc[PERIOD:]), int((r["trades"].opened >= PERIOD).sum())),
                                              "yearly": summary(r["pnl"].loc[PERIOD:])["yearly"]}
    re_ = simulate(s, rules, Sizing("shares", 1, 1), Costs.equities())
    out["MU_current_rules_1to1_equity_costs"] = {**short(summary(re_["pnl"].loc[PERIOD:]), int((re_["trades"].opened >= PERIOD).sum())),
                                                "yearly": summary(re_["pnl"].loc[PERIOD:])["yearly"],
                                                "trades": re_["trades"][re_["trades"].opened >= PERIOD][["opened", "closed", "pnl"]].astype(str).to_dict("records")}
    hold = (px["MU"].diff() - px["QQQ"].diff()).loc[PERIOD:]          # always long 1 MU / short 1 QQQ
    out["MU_static_hold_1to1_no_costs"] = short(summary(hold.fillna(0)))
    json.dump(out, open(ROOT / "results/mu_one_to_one.json", "w"), indent=1, default=str)
    print(json.dumps({k: v for k, v in out.items() if k.startswith("MU_")}, indent=1, default=str)[:3000])


if __name__ == "__main__":
    main()
