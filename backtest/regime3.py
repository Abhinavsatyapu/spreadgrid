import pickle, numpy as np, json
R = pickle.load(open("regime_rows.pkl", "rb")); rows, feats = R["rows"], R["feats"]
rank = lambda a: np.argsort(np.argsort(a)).astype(float)
ic = lambda x, y: float(np.corrcoef(rank(x), rank(y))[0, 1])
IS = np.array([r["is_"] for r in rows]); S = sorted(set(r["sym"] for r in rows))
EARLY = {"er30", "rng30", "mkt_er30"}
PRE = [f for f in feats if f not in EARLY]
out = {}
def model(name, fs, tgt, lam=100):
    y = np.array([r[tgt] for r in rows]); X = np.nan_to_num(np.array([[r[f] for f in fs] for r in rows], float))
    mu, sd = X[IS].mean(0), X[IS].std(0) + 1e-9; Z = (X - mu) / sd
    w = np.linalg.solve(Z[IS].T @ Z[IS] + lam * np.eye(len(fs)), Z[IS].T @ y[IS]); sc = Z @ w
    res = dict(ic_is=ic(sc[IS], y[IS]), ic_oos=ic(sc[~IS], y[~IS]), all_is=float(y[IS].sum()), all_oos=float(y[~IS].sum()), sel={},
               w={f: float(v) for f, v in zip(fs, w)}, mu=mu.tolist(), sd=sd.tolist(), feats=fs)
    line = f"{name:34s} IC IS {res['ic_is']:.3f} OOS {res['ic_oos']:.3f} | all-on IS {y[IS].sum():6.0f} OOS {y[~IS].sum():6.0f}"
    for frac in [0.3, 0.5, 0.7]:
        thr = np.quantile(sc[IS], 1 - frac); sel = sc >= thr
        d_oos = np.array([sum(y[i] for i in np.nonzero(~IS & sel)[0] if rows[i]["day"] == dd) for dd in sorted(set(r["day"] for r in rows if not r["is_"]))])
        res["sel"][frac] = dict(thr=float(thr), is_=float(y[IS & sel].sum()), oos=float(y[~IS & sel].sum()), days=int((~IS & sel).sum()),
                                oos_pos_days=float((d_oos > 0).mean()), oos_worst=float(d_oos.min()))
        line += f" | top{int(frac*100)}% IS {y[IS&sel].sum():6.0f} OOS {y[~IS&sel].sum():6.0f}"
    print(line); print("   top weights:", {f: round(v, 2) for f, v in sorted(res["w"].items(), key=lambda t: -abs(t[1]))[:6]})
    out[name] = res; return sc, y
sc_pre, y = model("PRE-OPEN model (09:30)", PRE, "pnl")
sc_ten, yl = model("10:00 model (trade from 10:00)", feats, "pnl_late")
# + stock filter: only names with positive IS P&L
good = {s for s in S if sum(r["pnl"] for r in rows if r["sym"] == s and r["is_"]) > 0}
print("stocks positive in-sample:", sorted(good))
gm = np.array([r["sym"] in good for r in rows])
for name, sc, yy in (("PRE", sc_pre, y), ("10:00", sc_ten, yl)):
    thr = np.quantile(sc[IS], 0.5); sel = (sc >= thr)
    print(f"{name}: stock filter only OOS {yy[~IS & gm].sum():6.0f} | model top50% OOS {yy[~IS & sel].sum():6.0f} | both OOS {yy[~IS & sel & gm].sum():6.0f} (stock-days {int((~IS & sel & gm).sum())})")
# daily allocator: each day trade the top N names by 10:00 score
days = sorted(set(r["day"] for r in rows))
for N in (3, 6, 9):
    tot = {True: 0.0, False: 0.0}
    for dd in days:
        idx = [i for i, r in enumerate(rows) if r["day"] == dd]; idx.sort(key=lambda i: -sc_ten[i])
        tot[rows[idx[0]]["is_"]] += sum(yl[i] for i in idx[:N])
    print(f"allocator 10:00 top-{N}/day: IS {tot[True]:6.0f} OOS {tot[False]:6.0f}")
json.dump(out, open("regime_models.json", "w"))
