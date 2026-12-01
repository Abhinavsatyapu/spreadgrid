"""Universe-expansion study for the stat-arb rule (research only; live config untouched).

Question: can more pairs be added without lowering win rate / PF or deepening max DD?
Same OOS setup as research/statarb_scan_bt.py and statarb_cap_sweep.py: 60m bars, OOS from 2024-07-01, live
signal rule START_RULE (unchanged), walk-forward scanner (re-score every 7 bars on the trailing 900 bars only),
fills next bar, taker 4.5 bp + slippage, funding long 6.5%/yr short 3%/yr, $150 stop per pair.

Liquidity (both legs), from one Hyperliquid snapshot (results/statarb_liquidity_snapshot.json; using today's
liquidity for the whole history is a look-ahead on WHICH names are liquid, stated in the report):
  live gate   day volume >= $300k and impact spread <= 20 bp      (= the live scanner today)
  strict gate day volume >= $1M, open interest >= $500k, impact spread <= 10 bp,
              depth within 25 bp >= $25k on the thinner side, depth within 10 bp >= $5k
Liquidity-adjusted slippage per leg per side (replaces the flat 3 bp; never below it):
  slip_bp = max(3, impact_bp / 2) + 25 * leg_notional / depth25            (walk the book linearly)
  US names without a Hyperliquid perp (research-only universe): 5 bp, and they CANNOT be traded on HL.
Cells (pre-declared, nothing tuned on this data; each counts as a trial for DSR):
  core17           live core pairs only                                   max_open 8
  hl_live          core + scanner, live liquidity gate, live scanner caps  max_open 8
  hl_liq           core + scanner, strict liquidity gate                   max_open 8
  hl_liq_q         hl_liq + stricter pair quality (p <= 0.01, HL <= 60, Hurst < 0.40, corr >= 0.70)  max_open 8
  hl_liq_q10       hl_liq_q                                                max_open 10
  us_q             strict-gated HL names + 40 liquid US stocks (no HL perp), strict quality  max_open 8
  us_q10           us_q                                                    max_open 10
    -> results/statarb_expand.json"""
from __future__ import annotations

import json
import multiprocessing as mp
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import statarb_v2 as M  # noqa: E402
from spreadgrid import statarb2 as S  # noqa: E402
from spreadgrid import statarb_scan as SC  # noqa: E402

EVERY = 7
PRIOR_TRIALS = 36126          # results/statarb_midfreq.json n_trials (all earlier stat-arb trials)
US_EXTRA = ("ADBE CRM INTU TXN ADI KLAC MCHP ON NXPI MPWR CDNS SNPS ANET WDAY DDOG SNOW MDB ZS FTNT TEAM SHOP UBER "
            "ABNB PYPL MARA RIOT CLSK HUT WULF APP SOUN PATH OKTA TTD ROKU AFRM UPST ALAB VRT ENTG").split()
STRICT_Q = dict(max_p=0.01, hl_max=60.0, max_hurst=0.40, min_corr=0.70)
LIVE_CAPS = dict(max_active=30, max_per_ticker=3)
LIQ_STRICT = dict(vlm=1e6, oi=5e5, impact_bp=10.0, depth25=25e3, depth10=5e3)
LEG_USD = 600.0
_G: dict = {}


def liq_gate(r: dict, strict: bool) -> bool:
    if r is None:
        return False
    if not strict:
        return r["vlm"] >= 3e5 and (r["impact_bp"] is None or r["impact_bp"] <= 20)
    g = LIQ_STRICT
    return (r["vlm"] >= g["vlm"] and r["oi_usd"] >= g["oi"] and r["impact_bp"] is not None and r["impact_bp"] <= g["impact_bp"]
            and (r["depth25"] or 0) >= g["depth25"] and (r["depth10"] or 0) >= g["depth10"])


def slip_bp(sym: str, liq: dict) -> float:
    r = liq.get(sym)
    if r is None:
        return 5.0
    d = r.get("depth25") or 0.0
    walk = 25.0 * LEG_USD / d if d > 0 else 50.0
    return max(3.0, (r["impact_bp"] or 6.0) / 2.0) + walk


def load_us(idx) -> pd.DataFrame:
    import yfinance as yf
    x = yf.download(US_EXTRA, period="730d", interval="60m", auto_adjust=True, progress=False, threads=True)["Close"]
    x.index = x.index.tz_convert("UTC")
    return x.reindex(idx)


def _scan_job(t):
    LP, w = _G["LP"], SC.RULES["win"]
    return t, SC.scan({s: LP[s][t - w:t] for s in LP}, _G["rules"])


def requalify(sc: dict, q: dict | None) -> dict:
    if not q:
        return sc
    rules = {**SC.RULES, **q}
    out = {}
    for k, v in sc.items():
        if v["corr"] < q["min_corr"]:
            continue
        v = dict(v)
        v["qualified"] = SC.qualifies(v, rules)
        out[k] = v
    return out


def main():
    t0 = time.time()
    M.D = D = M.Data()
    liq = json.load(open(ROOT / "results/statarb_liquidity_snapshot.json"))["liq"]
    hl_syms = [s for s in liq if s != "QQQ" and s in D.px.columns and D.px[s].notna().sum() > 1500]
    live_u = [s for s in hl_syms if liq_gate(liq[s], False)]
    strict_u = [s for s in hl_syms if liq_gate(liq[s], True)]
    us = load_us(D.idx)
    us_u = [s for s in US_EXTRA if s in us and us[s].notna().sum() > 1500 and s not in D.px.columns]
    px = pd.concat([D.px, us[us_u]], axis=1)
    union = sorted(set(live_u) | set(strict_u) | set(us_u)) + ["QQQ"]
    LP = {s: np.log(px[s].astype(float).ffill(limit=3).to_numpy()) for s in union}
    _G.update(LP=LP, rules={**SC.RULES, **LIVE_CAPS})
    times = list(range(D.oos0, D.n, EVERY))
    print(f"HL hist {len(hl_syms)} | live-gate {len(live_u)} | strict-gate {len(strict_u)} | US extra {len(us_u)} | "
          f"union {len(union)} | {len(times)} scans", flush=True)
    with mp.get_context("fork").Pool(7) as pool:
        scans = dict(pool.imap_unordered(_scan_job, times, chunksize=4))
    print(f"scans done {time.time() - t0:.0f}s", flush=True)
    core = {M.pid(p) for p in M.universe("qqq")}
    cells = {"core17": (None, None, 8), "hl_live": (set(live_u), None, 8), "hl_liq": (set(strict_u), None, 8),
             "hl_liq_q": (set(strict_u), STRICT_Q, 8), "hl_liq_q10": (set(strict_u), STRICT_Q, 10),
             "us_q": (set(strict_u) | set(us_u), STRICT_Q, 8), "us_q10": (set(strict_u) | set(us_u), STRICT_Q, 10)}
    fam = json.load(open(ROOT / "results/statarb_v2.json")).get("families") or []
    fam_sr = [f["sharpe"] / np.sqrt(M.ANN) for f in fam if f.get("sharpe") is not None]
    trials = PRIOR_TRIALS + len(cells)
    v = M.START_RULE
    out = dict(setup=dict(prior_trials=PRIOR_TRIALS, trials=trials, liq_strict=LIQ_STRICT, strict_quality=STRICT_Q,
                          live_caps=LIVE_CAPS, leg_usd=LEG_USD, every_bars=EVERY,
                          universe=dict(hl_with_history=len(hl_syms), live_gate=live_u, strict_gate=strict_u, us_extra=us_u)),
               cells={})
    cache: dict = {}
    for name, (uni, q, cap) in cells.items():
        active, mask = {}, {}
        for k in core:
            a, b = k.split("/")
            active[k] = dict(a=a, b=b)
        rules = {**SC.RULES, **LIVE_CAPS, **(q or {})}
        for i, t in enumerate(times):
            t1 = times[i + 1] if i + 1 < len(times) else D.n
            if uni is not None:
                ok = uni | {"QQQ"}
                sc = {k: s for k, s in scans[t].items() if s["a"] in ok and s["b"] in ok}
                sc = requalify(sc, q)
                lp = {s: LP[s][t - SC.RULES["win"]:t] for s in ok if s in LP}
                active, _, _ = SC.update_active(active, sc, lp, core, rules)
            for k in active:
                mask.setdefault(k, np.zeros(D.n, bool))[t:t1] = True
        keys = sorted(mask)
        cols = {c: [] for c in ("A", "B", "Z", "al", "tm", "qa", "qb")}
        slips = []
        for k in keys:
            a, b = k.split("/")
            if k not in cache:
                A = px[a].astype(float).ffill().to_numpy(); B = px[b].astype(float).ffill().to_numpy()
                x, y = np.log(A), np.log(B)
                beta = S.BETA_FN[v["beta"]](x, y, S.BETA_W[v["beta"]])
                z = S.zscore(x, y, beta, v["L"])
                hl = S.rolling_half_life(x, y, beta)
                qa, qb = S.shares_for("shares" if b == "QQQ" else "dollar", A, B, beta, 1000.0)
                cache[k] = (A, B, z, S.tmax_from_hl(hl, v["tk"], v["L"]), qa, qb)
            A, B, z, tm, qa, qb = cache[k]
            al = mask[k] & D.allow_bond & np.isfinite(A) & np.isfinite(B)
            for c, arr in zip(cols, (A, B, z, al, tm, qa, qb)):
                cols[c].append(arr)
            slips.append((slip_bp(a, liq), slip_bp(b, liq)))
        st = lambda c: np.column_stack(cols[c])  # noqa: E731
        pnl, pa, en, T = S.simulate(st("A"), st("B"), st("Z"), st("al"), st("tm"), st("qa"), st("qb"), D.ty,
                                    start=D.oos0 - 1, z_in=v["z_in"], z_out=v["z_out"], z_stop=v["z_stop"],
                                    entry=v["entry"], max_open=cap, usd_stop=150.0, **M.COST)
        flat = M.stats(pnl.sum(1), T)
        # liquidity-adjusted slippage: extra (slip - 3 bp) on both legs, entry and exit, charged at the exit bar
        pnl2, T2 = pnl.copy(), T.copy()
        extra = np.zeros(len(T2))
        A_, B_ = st("A"), st("B")
        for j, r in enumerate(T2.itertuples()):
            k, e, x_ = int(r.k), int(r.entry), int(r.exit)
            sa, sb = slips[k]
            na = abs(r.qa) * (A_[e, k] + A_[min(x_, len(A_) - 1), k])
            nb = abs(r.qb) * (B_[e, k] + B_[min(x_, len(B_) - 1), k])
            extra[j] = (na * (sa - 3.0) + nb * (sb - 3.0)) * 1e-4
            pnl2[min(x_, len(pnl2) - 1), k] -= extra[j]
        T2["pnl"] = T2.pnl - extra
        s = M.stats(pnl2.sum(1), T2, n_trials=trials, sr_pool=fam_sr)
        T2["pair"] = [keys[int(k)] for k in T2.k]
        scan_pairs = T2[~T2.pair.isin(core)]
        pp = scan_pairs.groupby("pair").pnl.agg(["count", "sum", lambda x: (x > 0).mean() * 100])
        s.update(flat_cost=dict(net=flat["net"], win_pct=flat["win_pct"], pf=flat["pf"], max_dd=flat["max_dd"]),
                 liq_cost_usd=round(float(extra.sum()), 2), pairs_ever_active=len(keys), max_open=cap,
                 scanner_trades=int(len(scan_pairs)), scanner_net=round(float(scan_pairs.pnl.sum()), 2),
                 scanner_win_pct=round(float((scan_pairs.pnl > 0).mean() * 100), 1) if len(scan_pairs) else None,
                 core_trades=int(len(T2) - len(scan_pairs)),
                 top_scanner_pairs=[dict(pair=i, trades=int(r["count"]), net=round(float(r["sum"]), 2),
                                         win_pct=round(float(r["<lambda_0>"]), 1))
                                    for i, r in pp.sort_values("sum", ascending=False).iterrows()][:15])
        s.pop("sharpe_ci", None)
        out["cells"][name] = s
        print(name, {k: s[k] for k in ("trades", "net", "max_dd", "win_pct", "pf", "sharpe", "dsr", "pairs_ever_active",
                                       "scanner_trades", "scanner_net", "scanner_win_pct", "liq_cost_usd")}, flush=True)
    json.dump(M._clean(out), open(ROOT / "results/statarb_expand.json", "w"), indent=1)
    print(f"done {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
