"""Risk-layer calibration and robustness of the selected rule (starting rule, which won the honest OOS
comparison in research/statarb_v2.py): $ stop x max open pairs, cost stress, per-fold stability,
leave-one-pair-out. Signal parameters are NOT re-optimised here.   -> results/statarb_v2_risk.json"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import statarb_v2 as M  # noqa: E402
from spreadgrid import statarb2 as S  # noqa: E402


def run(pairs, a, b, usd_stop, max_open, cost=None, sizing="shares"):
    cost = cost or M.COST
    cols = {k: [] for k in ("A", "B", "Z", "al", "tm", "qa", "qb")}
    v = M.START_RULE
    for p in pairs:
        A, B, sig, hl, allow, mode, vs = M.pair_inputs(p, sizing)
        bb, z = sig[(v["beta"], v["L"])]
        qa, qb = M.size_arrays(A, B, bb, mode, vs)
        al = allow[v["filt"]].copy(); al[:a] = False; al[b:] = False
        for k, x in zip(cols, (A, B, z, al, S.tmax_from_hl(hl[v["beta"]], v["tk"], v["L"]), qa, qb)):
            cols[k].append(x)
    st = lambda k: np.column_stack(cols[k])  # noqa: E731
    pnl, _, _, T = S.simulate(st("A"), st("B"), st("Z"), st("al"), st("tm"), st("qa"), st("qb"), M.D.ty,
                              start=max(1, a - 1), z_in=v["z_in"], z_out=v["z_out"], z_stop=v["z_stop"],
                              entry=v["entry"], usd_stop=usd_stop, max_open=max_open, **cost)
    T["pair"] = [M.pid(pairs[int(k)]) for k in T.k]
    return pnl.sum(1), T


def main():
    M.D = M.Data()
    pairs = M.universe("qqq")
    a = M.D.oos0
    out = {"grid": [], "cost": [], "folds": [], "lopo": []}
    for us in (0, 40, 60, 100, 150):
        for mo in (0, 6, 8, 12):
            pnl, T = run(pairs, a, M.D.n, us, mo)
            st = M.stats(pnl, T)
            out["grid"].append(dict(usd_stop=us, max_open=mo, **{k: st[k] for k in ("trades", "net", "max_dd", "sharpe", "calmar", "psr")}))
            print(out["grid"][-1], flush=True)
    for lab, c in (("base", M.COST), ("slip x2", dict(M.COST, slip_bps=6.0)), ("maker entry proxy", dict(M.COST, taker_bps=1.5)),
                   ("no funding", dict(M.COST, fund_long=0, fund_short=0)), ("zero cost", dict(taker_bps=0, slip_bps=0, fund_long=0, fund_short=0))):
        pnl, T = run(pairs, a, M.D.n, 100, 10, c)
        st = M.stats(pnl, T)
        out["cost"].append(dict(case=lab, **{k: st[k] for k in ("trades", "net", "max_dd", "sharpe")}))
    for fi, (fa, fb) in enumerate(M.D.folds):
        pnl, T = run(pairs, fa, fb, 100, 10)
        out["folds"].append(dict(fold=fi, start=str(M.D.idx[fa].date()), trades=len(T), net=round(float(pnl.sum()), 2)))
    for p in pairs:
        rest = [q for q in pairs if q != p]
        pnl, T = run(rest, a, M.D.n, 100, 10)
        st = M.stats(pnl, T)
        out["lopo"].append(dict(dropped=M.pid(p), net=st["net"], sharpe=st["sharpe"]))
    json.dump(M._clean(out), open(ROOT / "results/statarb_v2_risk.json", "w"), indent=1)
    print(json.dumps(out["cost"], indent=0)); print(out["folds"]); print(out["lopo"])




FINAL_RISK = dict(usd_stop=150.0, max_open=8)


def final():
    """The rule set that runs on paper: starting signal rule + pre-registered max 8 open pairs + $150
    catastrophe stop per pair (never hit in the backtest)."""
    M.D = M.Data()
    pairs = M.universe("qqq")
    a = M.D.oos0
    pnl, T = run(pairs, a, M.D.n, FINAL_RISK["usd_stop"], FINAL_RISK["max_open"])
    r = json.load(open(ROOT / "results/statarb_v2.json"))
    srs_n = r["n_variants"] * 20
    st = M.stats(pnl, T)
    d = M.D.daily(pnl, a)
    st.update(worst_day=round(float(d.min()), 2), best_day=round(float(d.max()), 2),
              ticker_leg=round(float(T.pnl_a.sum()), 2), qqq_leg=round(float(T.pnl_b.sum()), 2),
              long_spread=int((T.side > 0).sum()), short_spread=int((T.side < 0).sum()),
              avg_win=round(float(T.pnl[T.pnl > 0].mean()), 2), avg_loss=round(float(T.pnl[T.pnl <= 0].mean()), 2))
    # deflate: 1728 signal variants x 20 risk-layer cells; Sharpe dispersion from the 54 v2 families
    fam_sr = [f["sharpe"] / np.sqrt(M.ANN) for f in r["families"]]
    st["dsr_v2_trials"] = round(M.psr(d[d != 0] if False else d, M.dsr_sr0(fam_sr, srs_n)), 3)
    st["n_trials"] = srs_n
    out = dict(rule=M.START_RULE, risk=FINAL_RISK, pairs=[M.pid(p) for p in pairs], stats=st,
               per_pair=M.per_pair(T),
               equity=dict(ts=[str(M.D.idx[i]) for i in range(a, M.D.n, 7)], pnl=np.cumsum(pnl[a:])[::7].round(2).tolist()))
    json.dump(M._clean(out), open(ROOT / "results/statarb_v2_final.json", "w"), indent=1)
    T.to_csv(ROOT / "results/statarb_v2_final_trades.csv", index=False)
    print(json.dumps(M._clean(st), indent=1))


if __name__ == "__main__":
    final() if "--final" in sys.argv else (main(), final())
