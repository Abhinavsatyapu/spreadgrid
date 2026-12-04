"""
Options overlay backtest on the FINAL rulebook grid (18 US stocks, 1-minute bars, Feb-Dec 2023).

The grid itself is replayed by mmbt.Sim exactly as in rules_exp.py / ablation.py.
Options are NOT in the dataset, so they are priced with Black-Scholes:
  IV  = 20-session realised close-to-close vol x markup (default 1.15; real IV usually sits above RV)
        optional spot-vol: IV rises when the stock falls from the open (helps puts, hurts sold puts)
  expiry = the Friday weekly with >= 1 full trading day left (2023 single-stock weeklies)
  cost  = half-spread max($0.01, spread_pct x premium) per share each way + $0.03 per contract
  size  = "ideal" (fractional share-equivalents) or "lots" (rounded to whole 100-share contracts)

Overlays tested:
  A  no hedge (the grid as deployed)
  B  TRIGGER TAIL HEDGE: |inventory| >= trig steps AND trend t-stat against the position <= -tA
     -> buy an OTM put (long) / call (short) covering `cover` x inventory; exit when inventory
        <= 1 step, the trend stops being against us, or before the close.  B-R: same, but the grid's
        own stop/unwind is switched off (the option REPLACES dumping shares).
  C  LONG STRADDLE + GRID: C1 bought each morning, sold before the close;
     C2 weekly straddle held to Friday expiry; C3 = C2 + delta-hedged in stock every 30 min (gamma scalping)
  D  COVERED CALL IN RANGE: inventory >= 1 step and regime RANGE -> sell OTM call (long) / put (short)
     against it; buy back when inventory <= 0.5 step, regime leaves RANGE, or before the close.
In-sample = before 2023-08-01 (used to choose settings), out-of-sample = from 2023-08-01.
"""
import math, json, sys, pickle, os, itertools, numpy as np
from multiprocessing import Pool
from mmbt import Cfg, Sim
from stocks_real import DATA, STEP, phases
from ablation import FINAL

SYMS = sorted(DATA); SPLIT = "2023-08-01"; R = 0.05
NOSTOP = dict(FINAL, unwind=False, stop_spacings=99.0)
N_ = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))

def bs(S, K, T, v, call):
    if T <= 1e-6 or v <= 0:
        return (max(S - K, 0) if call else max(K - S, 0)), (1.0 if (call and S > K) else -1.0 if (not call and S < K) else 0.0)
    d1 = (math.log(S / K) + (R + 0.5 * v * v) * T) / (v * math.sqrt(T)); d2 = d1 - v * math.sqrt(T)
    if call: return S * N_(d1) - K * math.exp(-R * T) * N_(d2), N_(d1)
    return K * math.exp(-R * T) * N_(-d2) - S * N_(-d1), N_(d1) - 1

# ------------------------------------------------------------------ grid replays (cached)
def grid(args):
    sym, name, kw = args
    x = DATA[sym]; ph, ds, starts = phases(x["d"])
    sim = Sim(Cfg(**kw), x["c"].astype(float), ph, x["h"].astype(float), x["l"].astype(float), ds).run()
    ends = starts[1:] - 1; eq = np.r_[0.0, sim.eq[ends]]; eq[-1] = sim.final_pnl
    return sym, name, dict(q=sim.qs.copy(), t=sim.ts.copy(), daily=np.diff(eq))

def load_grids():
    f = "opt_grids.pkl"
    if os.path.exists(f): return pickle.load(open(f, "rb"))
    with Pool() as p: res = p.map(grid, [(s, n, kw) for s in SYMS for n, kw in (("FINAL", FINAL), ("NOSTOP", NOSTOP))])
    G = {}
    for s, n, r in res: G.setdefault(n, {})[s] = r
    pickle.dump(G, open(f, "wb")); return G

# ------------------------------------------------------------------ per-stock market context
def context(sym):
    x = DATA[sym]; c = x["c"].astype(float); d = x["d"]
    starts = np.r_[0, np.nonzero(d[1:] != d[:-1])[0] + 1, len(d)]
    closes = np.array([c[b - 1] for b in starts[1:]])
    lr = np.diff(np.log(closes))
    rv = np.array([np.std(lr[max(0, k - 20):k]) * math.sqrt(252) if k >= 5 else 0.30 for k in range(len(closes))])
    days = [d[a] for a in starts[:-1]]
    dte = []   # trading days to the weekly expiry (>= 1 full day left; Friday -> next Friday)
    for dd in days:
        wd = dd.weekday(); dte.append((4 - wd) if wd < 4 else 5)
    return c, starts, rv, dte, days

def cost(prem, n, spread):
    return n * max(0.01, spread * prem) + 0.03 * n / 100

# ------------------------------------------------------------------ overlays (return daily P&L array)
def overlay(sym, G, kind, P):
    c, starts, rv, dte, days = context(sym)
    g = G["NOSTOP" if P.get("replace") else "FINAL"][sym]; q, ts = g["q"], g["t"]
    out = np.zeros(len(starts) - 1); trades = 0; prem_paid = 0.0
    mk, sp, sv, lots = P.get("mk", 1.15), P.get("spread", 0.015), P.get("sv", True), P.get("lots", False)
    size = (lambda n: round(n / 100) * 100) if lots else (lambda n: n)
    for k in range(len(starts) - 1):
        a, b = starts[k], starts[k + 1]; m = b - a; iv0 = rv[k] * mk; o = c[a]
        def ivat(i): return iv0 * (1 + (20.0 * max(0.0, (o - c[i]) / o) if sv else 0.0))   # +20% rel. IV per 1% fall from the open
        def T(i, extra=0): return (dte[k] + extra + (m - (i - a)) / m) / 252
        pnl = 0.0
        if kind == "B":
            hold = None; cool = -1
            for i in range(a + 30, b - 6):
                inv = q[i] * c[i]; sgn = 1 if q[i] > 0 else -1
                if hold is None:
                    if i >= cool and abs(inv) >= P["trig"] * STEP * 0.95 and sgn * ts[i] <= -P["tA"]:
                        call = sgn < 0; K = c[i] * (1 + P["otm"] if call else 1 - P["otm"]); n = size(P["cover"] * abs(q[i]))
                        if n <= 0: continue
                        pr, _ = bs(c[i], K, T(i), ivat(i), call)
                        pnl -= pr * n + cost(pr, n, sp); prem_paid += pr * n; hold = (call, K, n); trades += 1
                else:
                    call, K, n = hold; s2 = -1 if call else 1
                    if abs(inv) <= STEP or s2 * ts[i] >= -0.5 or (q[i] != 0 and (q[i] > 0) != (s2 > 0)):
                        pr, _ = bs(c[i], K, T(i), ivat(i), call); pnl += pr * n - cost(pr, n, sp); hold = None; cool = i + 15
            if hold:
                call, K, n = hold; i = b - 6; pr, _ = bs(c[i], K, T(i), ivat(i), call); pnl += pr * n - cost(pr, n, sp)
        elif kind == "C1":
            n = size(P["steps"] * STEP / c[a + 30]); i0, i1 = a + 30, b - 6; K = c[i0]
            if n > 0:
                p0 = sum(bs(c[i0], K, T(i0), ivat(i0), cl)[0] for cl in (True, False)); p1 = sum(bs(c[i1], K, T(i1), ivat(i1), cl)[0] for cl in (True, False))
                pnl = (p1 - p0) * n - 2 * cost(p0 / 2, n, sp) - 2 * cost(p1 / 2, n, sp); prem_paid += p0 * n; trades += 1
        elif kind == "D":
            hold = None
            for i in range(a + 30, b - 6):
                inv = q[i] * c[i]; rng = abs(ts[i]) < 2.0 / 1.5
                if hold is None:
                    if rng and abs(inv) >= STEP:
                        call = q[i] > 0; K = c[i] * (1 + P["otm"] if call else 1 - P["otm"]); n = size(abs(q[i]))
                        if n <= 0: continue
                        pr, _ = bs(c[i], K, T(i), ivat(i), call); pnl += pr * n - cost(pr, n, sp); hold = (call, K, n); trades += 1
                else:
                    call, K, n = hold
                    if not rng or abs(inv) <= 0.5 * STEP or (q[i] > 0) != call:
                        pr, _ = bs(c[i], K, T(i), ivat(i), call); pnl -= pr * n + cost(pr, n, sp); hold = None
            if hold:
                call, K, n = hold; i = b - 6; pr, _ = bs(c[i], K, T(i), ivat(i), call); pnl -= pr * n + cost(pr, n, sp)
        out[k] = pnl
    if kind in ("C2", "C3"):   # weekly straddle held to expiry; marked each close; C3 delta-hedged every 30 min
        out[:] = 0.0; pos = None
        for k in range(len(starts) - 1):
            a, b = starts[k], starts[k + 1]; m = b - a; iv0 = rv[k] * mk; o = c[a]
            ivf = lambda i: iv0 * (1 + (20.0 * max(0.0, (o - c[i]) / o) if sv else 0.0))
            def Tk(i): return (pos["exp"] - k + (m - (i - a)) / m - 1) / 252 if pos else 0
            pnl = 0.0
            if pos is None and (days[k].weekday() == 0 or k == 0 or days[k].weekday() < days[k - 1].weekday()):
                i0 = a + 30; ex = k + (4 - days[k].weekday())
                n = size(P["steps"] * STEP / c[i0]); K = c[i0]
                if n > 0:
                    pos = dict(K=K, n=n, exp=ex, h=0.0, mark=0.0)
                    p0 = sum(bs(c[i0], K, (ex - k + (m - 30) / m) / 252, ivf(i0), cl)[0] for cl in (True, False))
                    pnl -= 2 * cost(p0 / 2, n, sp); pos["mark"] = p0 * n; prem_paid += p0 * n; trades += 1
                    start_i = i0
            if pos:
                lo = a + 30 if pnl != 0 else a
                for i in range(lo, b):
                    if kind == "C3" and (i - a) % 30 == 0 and i < b - 6:
                        tt = max(Tk(i), 1e-6)
                        dl = sum(bs(c[i], pos["K"], tt, ivf(i), cl)[1] for cl in (True, False)) * pos["n"]
                        tgt = -dl; tr = abs(tgt - pos["h"]); pnl -= tr * 0.01 + tr * c[i] * 0.00003; pos["h"] = tgt
                    if i > lo: pnl += pos["h"] * (c[i] - c[i - 1])
                    if i == b - 6 and pos["h"]:
                        pnl -= abs(pos["h"]) * 0.01; pos["h"] = 0.0          # hedge flat overnight, like the grid
                i = b - 1; expiring = k >= pos["exp"]
                val = sum(bs(c[i], pos["K"], 0 if expiring else max(Tk(i), 1e-6), ivf(i), cl)[0] for cl in (True, False)) * pos["n"]
                pnl += val - pos["mark"]; pos["mark"] = val
                if expiring:
                    intrinsic = abs(c[i] - pos["K"]) * pos["n"]
                    if intrinsic > 0: pnl -= cost(intrinsic / pos["n"], pos["n"], sp)   # sell the ITM leg
                    pos = None
            out[k] = pnl
    return out, trades, prem_paid

# ------------------------------------------------------------------ evaluation
DATES = None
def job(args):
    sym, kind, P = args
    if kind == "A": return sym, G[("NOSTOP" if P.get("replace") else "FINAL")][sym]["daily"], 0, 0.0, np.zeros(1)
    ov, n, prem = overlay(sym, G, kind, P)
    base = G["NOSTOP" if P.get("replace") else "FINAL"][sym]["daily"]
    return sym, base + ov, n, prem, ov

def evaluate(pool, kind, P):
    res = pool.map(job, [(s, kind, P) for s in SYMS], chunksize=1)
    D = np.array([r[1] for r in res]); port = D.sum(0); ov = sum(float(np.sum(r[4])) for r in res)
    def st(mask):
        d = port[mask]; per = D[:, mask].sum(1); srt = np.sort(d)
        eq = np.cumsum(d); dd = float((eq - np.maximum.accumulate(eq)).min())
        return dict(total=float(d.sum()), worst=float(d.min()), worst5=float(srt[:5].sum()), sd=float(d.std()),
                    sharpe=float(d.mean() / d.std() * math.sqrt(252)) if d.std() else 0.0, maxdd=dd, names=int((per > 0).sum()))
    return dict(IS=st(IS), OOS=st(~IS), trades=sum(r[2] for r in res), premium=sum(r[3] for r in res), overlay=ov,
                port=port.round(1).tolist(), per=dict(zip(SYMS, D.sum(1).round(0).tolist())))

def line(n, e):
    i, o = e["IS"], e["OOS"]
    return (f"{n:58s} IS {i['total']:8.0f} w5 {i['worst5']:7.0f} sh {i['sharpe']:5.2f} | OOS {o['total']:8.0f} w5 {o['worst5']:7.0f} "
            f"sh {o['sharpe']:5.2f} dd {o['maxdd']:7.0f} n+ {o['names']:2d} | trades {e['trades']:5d} overlay {e['overlay']:8.0f}")

G = load_grids()
_c = context("AAPL"); DATES = [str(d) for d in _c[4]]; IS = np.array([d < SPLIT for d in DATES])

if __name__ == "__main__":
    out = {"dates": DATES, "split": SPLIT, "runs": {}}
    def run(pool, name, kind, P):
        e = evaluate(pool, kind, P); out["runs"][name] = dict(kind=kind, P=P, **e); print(line(name, e), flush=True); return e
    with Pool() as p:
        run(p, "A. No hedge (grid as deployed)", "A", {})
        run(p, "A-R. No hedge, grid stop/unwind OFF", "A", {"replace": True})
        print("--- B: trigger tail hedge (choose on IS) ---", flush=True)
        bestB = None
        for trig, tA, otm, cover in itertools.product([2, 3], [1.0, 1.33, 2.0], [0.0, 0.01, 0.02], [0.5, 1.0]):
            P = dict(trig=trig, tA=tA, otm=otm, cover=cover); e = run(p, f"B trig{trig} tA{tA} otm{otm} cover{cover}", "B", P)
            if bestB is None or e["IS"]["total"] > bestB[1]["IS"]["total"]: bestB = (P, e)
        out["bestB"] = bestB[0]; print(">> best B on IS:", bestB[0], flush=True)
        for nm, extra in [("B* lots (whole contracts)", {"lots": True}), ("B* replaces stops (grid stop/unwind OFF)", {"replace": True}),
                          ("B* IV markup 1.0", {"mk": 1.0}), ("B* IV markup 1.3", {"mk": 1.3}), ("B* wide option spreads 3%", {"spread": 0.03}),
                          ("B* no spot-vol", {"sv": False})]:
            run(p, nm, "B", dict(bestB[0], **extra))
        print("--- C: long straddle + grid ---", flush=True)
        for steps in [1, 2, 5]:
            run(p, f"C1 intraday ATM straddle, {steps} steps notional", "C1", {"steps": steps})
            run(p, f"C2 weekly ATM straddle held, {steps} steps", "C2", {"steps": steps})
            run(p, f"C3 weekly straddle + delta-hedge 30m, {steps} steps", "C3", {"steps": steps})
        run(p, "C3 2 steps, IV markup 1.0 (cheap vol)", "C3", {"steps": 2, "mk": 1.0})
        print("--- D: covered call/put in RANGE ---", flush=True)
        bestD = None
        for otm in [0.0, 0.005, 0.01, 0.02]:
            e = run(p, f"D otm{otm}", "D", {"otm": otm})
            if bestD is None or e["IS"]["total"] > bestD[1]["IS"]["total"]: bestD = ({"otm": otm}, e)
        out["bestD"] = bestD[0]
        run(p, "D* IV markup 1.3 (rich vol)", "D", dict(bestD[0], mk=1.3)); run(p, "D* lots", "D", dict(bestD[0], lots=True))
    json.dump(out, open("options_bt.json", "w"))
