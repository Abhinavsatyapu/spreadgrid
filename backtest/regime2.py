import pickle, numpy as np, json, math
from stocks_real import DATA
R = pickle.load(open("regime_rows.pkl", "rb")); rows, feats = R["rows"], R["feats"]
rank = lambda a: np.argsort(np.argsort(a)).astype(float)
ic = lambda x, y: float(np.corrcoef(rank(x), rank(y))[0, 1])
# same-day realised choppiness
def er(c): p = np.abs(np.diff(c)).sum(); return abs(c[-1]-c[0])/p if p else 0
ER = {}
for s in DATA:
    x = DATA[s]; d = x["d"]; c = x["c"].astype(float); st = np.r_[0, np.nonzero(d[1:] != d[:-1])[0]+1, len(d)]
    ER[s] = [er(c[a:b]) for a, b in zip(st[:-1], st[1:])]
for r in rows: r["er_today"] = ER[r["sym"]][r["k"]]
IS = np.array([r["is_"] for r in rows]); y = np.array([r["pnl"] for r in rows]); ert = np.array([r["er_today"] for r in rows])
print("PREMISE  IC(same-day ER, grid P&L): IS %.3f OOS %.3f" % (ic(ert[IS], y[IS]), ic(ert[~IS], y[~IS])))
q = np.quantile(ert, [.2,.4,.6,.8]); b = np.searchsorted(q, ert)
print("  P&L by same-day ER quintile (choppy -> trending):", [round(float(y[b==i].mean()),2) for i in range(5)], " share of days positive:", [round(float((y[b==i]>0).mean()),2) for i in range(5)])
print("FORECASTABILITY of today's ER:")
for ft in ["er1","er5","ac5","vr5","rvr","gap","trend5","dvol","mkt_er1","er30","mkt_er30"]:
    x = np.nan_to_num(np.array([r[ft] for r in rows])); print(f"  {ft:9s} IC IS {ic(x[IS], ert[IS]):6.3f}  OOS {ic(x[~IS], ert[~IS]):6.3f}")
# stock identity persistence
S = sorted(DATA); isp = {s: sum(r["pnl"] for r in rows if r["sym"]==s and r["is_"]) for s in S}; oos = {s: sum(r["pnl"] for r in rows if r["sym"]==s and not r["is_"]) for s in S}
print("STOCK PERSISTENCE IC(IS P&L, OOS P&L) = %.3f" % ic(np.array([isp[s] for s in S]), np.array([oos[s] for s in S])))
top = sorted(S, key=lambda s: -isp[s])[:6]; print("  top-6 on IS:", top, "-> OOS", round(sum(oos[s] for s in top)), " others OOS", round(sum(oos[s] for s in S if s not in top)))
print("  per stock IS/OOS:", {s: (round(isp[s]), round(oos[s])) for s in S})
# composite: ridge on z-scored features (IS fit), evaluate selection OOS
X = np.nan_to_num(np.array([[r[f] for f in feats] for r in rows], float))
mu, sd = X[IS].mean(0), X[IS].std(0) + 1e-9; Z = (X - mu)/sd
for lam in [10, 100, 1000]:
    A = Z[IS]; w = np.linalg.solve(A.T@A + lam*np.eye(len(feats)), A.T@y[IS]); sc = Z@w
    out = []
    for frac in [0.3, 0.5, 0.7]:
        thr = np.quantile(sc[IS], 1-frac); sel = sc >= thr
        out.append(f"top{int(frac*100)}%: IS {y[IS&sel].sum():7.0f} OOS {y[~IS&sel].sum():7.0f} (days {int((~IS&sel).sum())})")
    print(f"RIDGE lam {lam:5d} IC IS {ic(sc[IS], y[IS]):.3f} OOS {ic(sc[~IS], y[~IS]):.3f} | " + " | ".join(out))
    if lam == 100: print("   weights:", {f: round(float(v),3) for f, v in sorted(zip(feats, w), key=lambda t: -abs(t[1]))[:8]})
print("ALL ON: IS %.0f OOS %.0f" % (y[IS].sum(), y[~IS].sum()))
