"""
Beta-hedge backtest for a BOOK of grids (18 stocks, 2023, 1-minute bars, final rulebook).

1. Run the final rulebook grid on each stock (flat by close) and keep its per-minute position ($).
2. Market proxy = equal-weight index of the 18 stocks (SPY itself is not in the dataset).
   Caveat: the proxy contains the same names, so hedge effectiveness is somewhat overstated.
3. Beta of each stock vs the proxy, estimated from the PREVIOUS 5 sessions only (no look-ahead).
4. Book beta-dollars E_t = sum_i  pos_i($) * beta_i.  Hedge H_t in the proxy:
   rebalance every `every` minutes when |E + H| > band, to H = -E; cost `cost_bp` per $ traded;
   flat by close (grids are flat anyway).
5. Compare book P&L with and without the hedge.
"""
import json, math, numpy as np, pandas as pd
from multiprocessing import Pool
from mmbt import Cfg, Sim
from stocks_real import DATA, phases
from ablation import FINAL

SYMS = sorted(DATA)

def run(sym):
    x = DATA[sym]; ph, ds, starts = phases(x["d"])
    sim = Sim(Cfg(**FINAL), x["c"].astype(float), ph, x["h"].astype(float), x["l"].astype(float), ds).run()
    return sym, pd.Series(sim.qs*x["c"], index=pd.to_datetime(x["t"])), pd.Series(sim.eq, index=pd.to_datetime(x["t"])), pd.Series(x["c"].astype(float), index=pd.to_datetime(x["t"]))

if __name__ == "__main__":
    with Pool() as p: res = p.map(run, SYMS)
    pos = pd.DataFrame({s: a for s, a, _, _ in res}).sort_index()
    eq = pd.DataFrame({s: b for s, _, b, _ in res}).sort_index().ffill().fillna(0)
    px = pd.DataFrame({s: c for s, _, _, c in res}).sort_index().ffill().bfill()
    pos = pos.fillna(0)
    day = pd.Series(pos.index.date, index=pos.index)
    r = np.log(px).diff()
    first_bar = day.ne(day.shift())
    r[first_bar.values] = 0.0                                  # no overnight returns (book is flat overnight)
    idx_r = r.mean(1)                                          # equal-weight market proxy, 1-min log returns
    # betas from the previous 5 sessions
    days = sorted(set(day))
    beta = pd.DataFrame(1.0, index=pos.index, columns=SYMS)
    for k, d in enumerate(days):
        if k < 5: continue
        m = day.isin(days[k-5:k]).values
        X = idx_r[m].values; v = X.var()
        b = {s: float(np.cov(r[s][m].values, X)[0, 1]/v) if v > 0 else 1.0 for s in SYMS}
        sel = (day == d).values
        for s in SYMS: beta.loc[sel, s] = b[s]
    E = (pos*beta).sum(1)                                      # beta-dollars
    gross = pos.abs().sum(1)
    book_day = eq.sum(1).groupby(day.values).last().diff().fillna(eq.sum(1).groupby(day.values).last().iloc[0])
    idx_simple = np.expm1(idx_r)

    # index trend t-stat over 60 min (same session only)
    lvl = idx_r.fillna(0).groupby(day.values).cumsum()
    sig = idx_r.rolling(240, min_periods=60).std().bfill().values
    lv = lvl.values; dd0 = day.values
    tst = np.zeros(len(lv))
    pos_in_day = pd.Series(1, index=E.index).groupby(day.values).cumsum().values - 1
    for i in range(len(lv)):
        w = min(60, pos_in_day[i])
        tst[i] = (lv[i]-lv[i-w])/(sig[i]*math.sqrt(w)) if w >= 30 and sig[i] > 0 else 0.0

    def hedge(band, every, cost_bp, trend=None, frac=1.0):
        H = np.zeros(len(E)); h = 0.0; cost = 0.0; ev = E.values; dd = day.values; costs = np.zeros(len(E))
        for i in range(len(E)):
            last_of_day = i == len(E)-1 or dd[i+1] != dd[i]
            excess = ev[i] - math.copysign(band, ev[i]) if abs(ev[i]) > band else 0.0
            against = trend is None or (ev[i] > 0 and tst[i] < -trend) or (ev[i] < 0 and tst[i] > trend)
            if last_of_day: target = 0.0
            elif i % every == 0:
                target = -frac*excess if (excess and against) else (h if (trend is None and abs(ev[i] + h) <= band) else 0.0 if trend is not None else -frac*excess)
            else: target = h
            if target != h: costs[i] = abs(target - h)*cost_bp/1e4; h = target
            H[i] = h
        Hs = pd.Series(H, index=E.index)
        pnl = Hs.shift(1).fillna(0)*idx_simple.fillna(0) - pd.Series(costs, index=E.index)
        return pnl.groupby(day.values).sum(), float(np.abs(np.diff(np.r_[0, H])).sum()), float(costs.sum())

    out = {"no_hedge": None, "runs": {}}
    def stats(d):
        return dict(total=float(d.sum()), sd=float(d.std()), worst=float(d.min()), best=float(d.max()),
                    sharpe=float(d.mean()/d.std()*math.sqrt(252)) if d.std() else 0.0, pos=float((d > 0).mean()*100))
    base = book_day
    out["no_hedge"] = stats(base)
    # intraday risk: minute-level book P&L volatility
    book_min = eq.sum(1).diff().fillna(0)
    out["no_hedge"]["min_sd"] = float(book_min.std())
    out["exposure"] = dict(avg_abs_beta_dollars=float(E.abs().mean()), max_abs_beta_dollars=float(E.abs().max()),
                           avg_gross=float(gross.mean()), max_gross=float(gross.max()),
                           diversification=float(E.abs().mean()/max(gross.mean(), 1e-9)))
    print("no hedge     ", {k: round(v, 1) for k, v in out["no_hedge"].items()})
    print("exposure     ", {k: round(v, 2) for k, v in out["exposure"].items()})
    grid = [(2000, 5, 1.0, None), (4000, 5, 1.0, None), (6000, 15, 1.0, None), (10000, 15, 1.0, None), (10000, 30, 1.0, None),
            (15000, 30, 1.0, None), (6000, 5, 1.0, 1.0), (6000, 5, 1.0, 2.0), (10000, 5, 1.0, 1.0), (10000, 15, 1.0, 1.5), (4000, 5, 1.0, 1.5)]
    for band, every, cost, trend in grid:
        hp, traded, c = hedge(band, every, cost, trend)
        tot = base.add(hp, fill_value=0)
        hm_pnl = None
        s = stats(tot); s.update(hedge_pnl=float(hp.sum()), hedge_cost=c, traded=traded)
        key = f"excess over ${band}, every {every} min" + (f", only if index trend |t|>{trend} against book" if trend else "")
        out["runs"][key] = s
        print(f"{key:34s}", {k: round(v, 1) for k, v in s.items()})
    out["daily_no_hedge"] = base.round(2).tolist()
    BEST = (10000, 15, 1.0, 1.5)
    hp, _, _ = hedge(*BEST)
    out["daily_hedged"] = base.add(hp, fill_value=0).round(2).tolist()
    out["days"] = [str(d) for d in base.index]
    json.dump(out, open("hedge_bt.json", "w"))
