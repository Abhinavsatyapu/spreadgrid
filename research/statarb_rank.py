"""Apples-to-apples ranking of the paper books (research only; live config untouched).

One walk-forward OOS backtest, same period and costs for every book:
  Period   60m bars, OOS 2024-07-01 .. last complete hourly bar; also the last 12 months;
           book C is 30m and only has ~60 trading days of history, so it is also compared
           with the hourly books on that common window.
  Costs    4.5 bp taker + per-name liquidity slippage + funding, as in
           research/statarb_institutional.py (slip = max(3 bp, $500 VWAP impact from
           data/hl_l2_snapshot.json) per leg per side; funding 6.5%/yr long, 3%/yr short).
  Scanner  re-scored every 7 bars on the trailing 900 bars only; live caps (max 30 active,
           3 per ticker); a pair may open new trades only while active; open trades always
           run to their own exit. Liquidity gates use today's snapshot (look-ahead on WHICH
           names are liquid, stated in the report).

Books (pre-declared; nothing tuned on this run):
  Live        current Live rule: core-17 pairs only for new entries, z_stop 4, time stop 3x HL
  Live-29     previous Live rule: core + scanner (live liquidity gate), same stops (reference)
  A           Live-29 universe, z_stop 5, time stop 6x HL
  B           Live-29 universe, live stops, ML meta-label gate p >= 0.5 (purged walk-forward)
  C           30m bars, lookbacks scaled to the same clock time, A-stops; short history
  D           core + scanner with the strict both-leg liquidity and quality gate, live stops
  E           Live (core-17) + no new entries from 1 session before to 1 session after either
              stock leg's earnings (research definition; a live book E may still be in flight)

Composite rank = average of ranks on net, Sharpe, max DD (shallower is better), win %, PF.
    python research/statarb_rank.py  -> results/statarb_rank.json, docs/statarb_rank.md
"""
from __future__ import annotations

import json
import math
import multiprocessing as mp
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import statarb_v2 as M  # noqa: E402
import statarb_expand as EX  # noqa: E402
import statarb_institutional as I  # noqa: E402
import statarb_midfreq as MF  # noqa: E402
import statarb_winrate as W  # noqa: E402
from edge_search import dsr_sr0, psr  # noqa: E402
from spreadgrid import statarb2 as S  # noqa: E402
from spreadgrid import statarb_scan as SC  # noqa: E402

CAPITAL = 12_000.0
MAX_OPEN, USD_STOP = 8, 150.0
LIVE_STOPS = dict(z_in=2.0, z_out=0.5, z_stop=4.0, tk=3.0)
ASTOPS = dict(z_in=2.0, z_out=0.5, z_stop=5.0, tk=6.0)
PRIOR_TRIALS = 36626          # results/statarb_institutional.json
N_BOOKS = 7
RANK_KEYS = ("net", "sharpe", "max_dd", "win_pct", "pf")
LIVE_CAPS = EX.LIVE_CAPS
STRICT_Q = EX.STRICT_Q


def enrich(st, p, T, a, b, sr0):
    """Add return on $12k, Calmar, average trade, and DSR to a tstats row."""
    st = dict(st)
    st.pop("_d", None); st.pop("_sr", None)
    st["avg_trade"] = st.get("exp_trade")
    st["ret_pct"] = round(100.0 * st["net"] / CAPITAL, 2) if st.get("net") is not None else None
    dd = st.get("max_dd") or 0.0
    st["calmar"] = round(st["net"] / -dd, 2) if dd < 0 else None
    if "_d_keep" in st:
        st.pop("_d_keep")
    return st


def stats_of(p, T, a, b, sr0):
    st = W.tstats(p, T, a, b, sr0=sr0)
    d = st.pop("_d")
    st.pop("_sr", None)
    st["avg_trade"] = st.get("exp_trade")
    st["ret_pct"] = round(100.0 * st["net"] / CAPITAL, 2)
    dd = st.get("max_dd") or 0.0
    st["calmar"] = round(st["net"] / -dd, 2) if dd < 0 else None
    st["dsr"] = round(psr(d, sr0), 3) if sr0 is not None and len(d) else None
    st["oos_days"] = int(len(d))
    return st


def run(U, allow, z_stop, tmax, start, end=None):
    return I.run_sim(U, U["Z"], allow, LIVE_STOPS["z_in"], LIVE_STOPS["z_out"], start, end=end,
                     z_stop=z_stop, tmax=tmax, max_open=MAX_OPEN)


def pack(keys, px, allow_bond, LIQ):
    """Price / z / size / cost columns for a list of pair keys, plus both time-stop lengths."""
    v = M.START_RULE
    cols = {c: [] for c in ("A", "B", "Z", "hl", "qa", "qb", "cA", "cB", "tm3", "tm6")}
    for k in keys:
        a, b = k.split("/")
        A = px[a].astype(float).ffill().to_numpy()
        B = px[b].astype(float).ffill().to_numpy()
        x, y = np.log(A), np.log(B)
        beta = S.BETA_FN[v["beta"]](x, y, S.BETA_W[v["beta"]])
        z = S.zscore(x, y, beta, v["L"])
        hl = S.rolling_half_life(x, y, beta)
        qa, qb = S.shares_for("shares" if b == "QQQ" else "dollar", A, B, beta, 1000.0)
        fin = allow_bond & np.isfinite(A) & np.isfinite(B)
        cols["A"].append(A); cols["B"].append(B); cols["Z"].append(z); cols["hl"].append(hl)
        cols["qa"].append(qa); cols["qb"].append(qb)
        cols["cA"].append(np.full(len(A), I.cost_frac(a, LIQ)))
        cols["cB"].append(np.full(len(B), I.cost_frac(b, LIQ)))
        cols["tm3"].append(S.tmax_from_hl(hl, 3.0, v["L"]))
        cols["tm6"].append(S.tmax_from_hl(hl, 6.0, v["L"]))
        cols.setdefault("fin", []).append(fin)
    U = {k: np.ascontiguousarray(np.column_stack(x)) for k, x in cols.items() if k != "cA" and k != "cB"}
    # simx wants 1-d per-leg costs
    U["cA"] = np.ascontiguousarray([c[0] for c in cols["cA"]])
    U["cB"] = np.ascontiguousarray([c[0] for c in cols["cB"]])
    U["fin"] = np.ascontiguousarray(np.column_stack(cols["fin"]))
    U["tm"] = U["tm3"]
    return U


def active_mask(core, scans, times, n, uni, q, caps):
    """Walk-forward active set; core pairs are always on."""
    active = {k: dict(a=k.split("/")[0], b=k.split("/")[1]) for k in core}
    mask = {k: np.zeros(n, bool) for k in core}
    rules = {**SC.RULES, **caps, **(q or {})}
    for i, t in enumerate(times):
        t1 = times[i + 1] if i + 1 < len(times) else n
        if uni is not None:
            ok = uni | {"QQQ"}
            sc = {k: s for k, s in scans[t].items() if s["a"] in ok and s["b"] in ok}
            sc = EX.requalify(sc, q)
            lp = {s: EX._G["LP"][s][t - SC.RULES["win"]:t] for s in ok if s in EX._G["LP"]}
            active, _, _ = SC.update_active(active, sc, lp, core, rules)
        for k in active:
            mask.setdefault(k, np.zeros(n, bool))[t:t1] = True
    for k in core:
        mask[k][:] = True
    return mask


def allow_of(U, keys, mask, extra=None):
    al = np.zeros(U["Z"].shape, bool)
    for j, k in enumerate(keys):
        m = mask[k] if k in mask else False
        al[:, j] = U["fin"][:, j] & m
    if extra is not None:
        al &= extra
    return al


def rank_rows(rows: dict, keys=RANK_KEYS):
    """Average rank across metrics (1 = best). max_dd is better when shallower (higher)."""
    names = list(rows)
    ranks = {n: {} for n in names}
    for k in keys:
        vals = []
        for n in names:
            v = rows[n].get(k)
            vals.append((n, v if v is not None and np.isfinite(v) else None))
        present = [(n, v) for n, v in vals if v is not None]
        missing = [n for n, v in vals if v is None]
        # sort descending except we already treat max_dd as "higher is better"
        present.sort(key=lambda x: x[1], reverse=True)
        i = 0
        while i < len(present):
            j = i
            while j + 1 < len(present) and present[j + 1][1] == present[i][1]:
                j += 1
            r = 0.5 * (i + 1 + j + 1)
            for n, _ in present[i:j + 1]:
                ranks[n][k] = r
            i = j + 1
        worst = len(present) + 1
        for n in missing:
            ranks[n][k] = float(worst)
    out = {}
    for n in names:
        avg = float(np.mean([ranks[n][k] for k in keys]))
        out[n] = dict(ranks=ranks[n], avg=round(avg, 2))
    order = sorted(names, key=lambda n: (out[n]["avg"], -rows[n].get("net") or 0))
    for i, n in enumerate(order, 1):
        out[n]["place"] = i
    return out, order


def fmt(st, k):
    v = st.get(k)
    if v is None:
        return "—"
    if k in ("net", "max_dd", "avg_trade"):
        return f"{v:+.2f}" if k != "max_dd" else f"{v:.2f}"
    if k in ("win_pct", "ret_pct", "sharpe", "calmar", "pf", "dsr", "avg"):
        return f"{v:.1f}" if k in ("win_pct", "ret_pct") else f"{v:.2f}" if k != "dsr" else f"{v:.3f}"
    return str(v)


def md_table(order, rows, rank=None, extra_note=None):
    cols = [("place", "#"), ("name", "Book"), ("trades", "Trades"), ("win_pct", "Win %"),
            ("net", "Net $"), ("ret_pct", "Ret % on $12k"), ("max_dd", "Max DD $"),
            ("pf", "PF"), ("sharpe", "Sharpe"), ("calmar", "Calmar"),
            ("avg_trade", "Avg trade $"), ("dsr", "DSR"), ("avg", "Rank avg")]
    lines = ["| " + " | ".join(c[1] for c in cols) + " |",
             "| " + " | ".join("---" if c[0] != "name" else "---" for c in cols) + " |"]
    for i, n in enumerate(order, 1):
        st = rows[n]
        rec = dict(st, name=n, place=rank[n]["place"] if rank else i,
                   avg=rank[n]["avg"] if rank else None)
        lines.append("| " + " | ".join(fmt(rec, c[0]) if c[0] != "name" else rec["name"] for c in cols) + " |")
    if extra_note:
        lines.append("")
        lines.append(extra_note)
    return "\n".join(lines)


def write_md(out):
    oos, last12, common = out["oos"], out["last12"], out["common"]
    lines = [
        "# Paper-book ranking (walk-forward OOS, liquidity costs)",
        "",
        f"Generated {out['generated']} (Asia/Calcutta). Research only; the live engine, journals and "
        "shadow books were not changed. Script: `research/statarb_rank.py`.",
        "",
        "## Setup",
        "",
        f"- **Period (hourly):** {out['window'][0]} → {out['window'][1]} ({out['oos_days']} session days). "
        f"Last 12 months start {out['last12_start']}.",
        f"- **Book C window:** 30-minute bars {out['c_window'][0]} → {out['c_window'][1]} "
        f"({out['c_days']} session days). yfinance / the stored 5m panel only go back ~60 trading days; "
        "Hyperliquid keeps ~104 days of 30m candles. C cannot be scored on the full 2024-07..2026-11 span.",
        "- **Costs (every book):** 4.5 bp taker + per-name slippage = max(3 bp, measured $500 VWAP impact "
        "in `data/hl_l2_snapshot.json`) per leg per side, plus funding 6.5%/yr long and 3%/yr short. "
        "Same formula as `research/statarb_institutional.py`. Fills are the next bar after the decision.",
        "- **Risk:** max 8 open pairs, $1,000 gross per pair, $150 catastrophe stop. Return % is net / $12,000.",
        "- **Scanner:** walk-forward, every 7 hourly bars, trailing 900 bars, live caps (30 active, 3 per ticker). "
        "Today's liquidity snapshot decides which names pass the live or strict gate (look-ahead on membership, not on prices).",
        f"- **DSR** is deflated by {out['n_trials']:,} research trials "
        f"({PRIOR_TRIALS:,} through the institutional study + {N_BOOKS} books here). "
        "The deflator (sr0) is the institutional study's published value, so these DSRs are comparable to that report.",
        "",
        "### Book definitions",
        "",
        "| Book | What is tested |",
        "| --- | --- |",
        "| **Live · core 17** | Current Live rule: only the 17 core QQQ pairs may open. z_stop 4, time stop 3× half-life, bond filter. |",
        "| **Live-29** | The previous Live rule, for reference: core 17 + walk-forward scanner (live liquidity gate). Same stops. |",
        "| **A** | Live-29 universe and signals, wider stops: z_stop 5, time stop 6× half-life. |",
        "| **B** | Live-29 universe, live stops, meta-label gate p ≥ 0.5 (LightGBM, purged walk-forward with a 35-bar embargo; no probability → allowed). |",
        "| **C** | 30-minute bars, lookbacks scaled to the same clock time as the hourly rule (L=140, Kalman W=280, bond 280), A-stops, Live-29 pair set mapped onto 30m bars. |",
        "| **D** | Core 17 + scanner pairs that pass the strict both-leg liquidity gate and the strict quality bar (p ≤ 0.01, HL ≤ 60, Hurst < 0.40, corr ≥ 0.70). Live stops. |",
        "| **E** | Live · core 17 plus an earnings blackout: no new entries from 1 session before to 1 session after either stock leg's scheduled earnings. Research definition only — a live shadow book E may still be landing separately. |",
        "",
        "Composite rank = average of the five ranks on **net**, **Sharpe**, **max drawdown** (shallower is better), "
        "**win rate**, and **profit factor**. Ties take the average rank. A missing profit factor is treated as last. "
        "The headline ranking uses the full hourly OOS window (C is excluded there). A second ranking includes C on the common short window.",
        "",
        "## Full OOS (Jul 2024 – Nov 2026), hourly books",
        "",
        md_table(oos["order"], oos["rows"], oos["rank"]),
        "",
        f"**Headline: {oos['order'][0]}** ranks first on the full sample "
        f"(rank-average {oos['rank'][oos['order'][0]]['avg']:.2f}).",
        "",
        "## Last 12 months",
        "",
        md_table(last12["order"], last12["rows"], last12["rank"]),
        "",
        "## Common window (book C's 30m history), all seven books",
        "",
        f"Window: {out['c_window'][0]} → {out['c_window'][1]}. Hourly books are the same simulations, "
        "sliced to this window (trades entered in the window). C trades about twice as often because it decides every 30 minutes.",
        "",
        md_table(common["order"], common["rows"], common["rank"]),
        "",
        "## Verdict",
        "",
    ]
    lines.extend(out["verdict"])
    lines += [
        "",
        "## Caveats",
        "",
        "- Today's Hyperliquid book and volume snapshot is applied to the whole history: that is a look-ahead on "
        "**which** names were liquid and on the **size** of slippage, not on prices or signals.",
        "- Book C's history is short (~60 session days). A good or bad number on that window is one episode, not a 2.5-year record.",
        "- Book B's gate is a purged walk-forward research model, not the exact weekly-retrain file the live shadow book B uses.",
        "- Book E here is the pre-registered Live + earnings ±1 session overlay. It is not a claim about whatever the other worker ships as a live book E.",
        "- The backtest of Live is the core-17 rule over the whole OOS period. It does not include the leftover scanner positions that the live paper book is still managing to their exits.",
        "- None of these DSRs is high. With 36,000+ trials already behind us, a Sharpe around 1 is not statistically decisive.",
        "- Paper only: next-bar fills, no queue position, no live-order rejects.",
        "",
        f"Runtime {out['elapsed_s']}s. n_trials = {out['n_trials']:,}.",
        "",
    ]
    (ROOT / "docs/statarb_rank.md").write_text("\n".join(lines))


def verdict_text(oos, last12, common):
    best, second = oos["order"][0], oos["order"][1]
    b, s = oos["rows"][best], oos["rows"][second]
    live, live29 = oos["rows"]["Live · core 17"], oos["rows"]["Live-29 (core+scanner)"]
    c_best = common["order"][0]
    cC = common["rows"].get("C (30m + A-stops)")
    lines = [
        f"On the full out-of-sample window, **{best}** is the best all-round book: "
        f"{b['trades']} trades, win rate {b['win_pct']}%, net ${b['net']:+,.2f} ({b['ret_pct']}% on $12k), "
        f"max drawdown ${b['max_dd']:,.2f}, profit factor {b['pf']}, Sharpe {b['sharpe']}, Calmar {b['calmar']}. "
        f"Second is **{second}** (net ${s['net']:+,.2f}, win {s['win_pct']}%, DD ${s['max_dd']:,.2f}).",
        "",
        f"The current Live rule (core 17 only) has net ${live['net']:+,.2f}, win {live['win_pct']}%, "
        f"DD ${live['max_dd']:,.2f}. The old 29-pair Live book has net ${live29['net']:+,.2f}, "
        f"win {live29['win_pct']}%, DD ${live29['max_dd']:,.2f}. "
        + ("The extra scanner pairs do not improve the full-sample record: they add trades but weaken net, "
           "profit factor or drawdown, which is why new Live entries were switched to the 17 core pairs."
           if live["net"] >= live29["net"] and live["max_dd"] >= live29["max_dd"]
           else "The 29-pair book still shows a different mix of net and drawdown than core-17; the composite rank is the fairest way to compare them."),
        "",
        f"Over the last 12 months the leader is **{last12['order'][0]}**. "
        f"On the short common window that book C can actually trade, **{c_best}** ranks first"
        + (f"; C itself has win {cC['win_pct']}%, net ${cC['net']:+,.2f}, DD ${cC['max_dd']:,.2f} on that window only."
           if cC else ".")
        + " That short window should not overturn the 2.5-year ranking.",
    ]
    return lines


def main():
    t0 = time.time()
    M.D = D = M.Data()
    LIQ = I.liq_table()
    liq_snap = json.load(open(ROOT / "results/statarb_liquidity_snapshot.json"))["liq"]
    inst = json.load(open(ROOT / "results/statarb_institutional.json"))
    sr0 = float(inst["sr0_per_day"])
    n_trials = PRIOR_TRIALS + N_BOOKS

    hl_syms = [s for s in liq_snap if s != "QQQ" and s in D.px.columns and D.px[s].notna().sum() > 1500]
    live_u = {s for s in hl_syms if EX.liq_gate(liq_snap[s], False)}
    strict_u = {s for s in hl_syms if EX.liq_gate(liq_snap[s], True)}
    union = sorted(set(live_u) | set(strict_u) | {"QQQ"})
    LP = {s: np.log(D.px[s].astype(float).ffill(limit=3).to_numpy()) for s in union if s in D.px}
    EX._G.update(LP=LP, rules={**SC.RULES, **LIVE_CAPS})
    times = list(range(D.oos0, D.n, EX.EVERY))
    print(f"HL {len(hl_syms)} | live-gate {len(live_u)} | strict {len(strict_u)} | {len(times)} scans", flush=True)
    with mp.get_context("fork").Pool(7) as pool:
        scans = dict(pool.imap_unordered(EX._scan_job, times, chunksize=4))
        print(f"scans done {time.time() - t0:.0f}s", flush=True)

        core = {M.pid(p) for p in M.universe("qqq")}
        mask_core = {k: np.ones(D.n, bool) for k in core}
        mask_29 = active_mask(core, scans, times, D.n, live_u, None, LIVE_CAPS)
        mask_D = active_mask(core, scans, times, D.n, strict_u, STRICT_Q, LIVE_CAPS)
        keys = sorted(set(mask_29) | set(mask_D) | set(core))
        print(f"pairs: core {len(core)} live-29 {len(mask_29)} D {len(mask_D)} union {len(keys)}", flush=True)

        U = pack(keys, D.px, D.allow_bond, LIQ)
        kidx = {k: j for j, k in enumerate(keys)}
        al_core = allow_of(U, keys, mask_core)
        al_29 = allow_of(U, keys, mask_29)
        al_D = allow_of(U, keys, mask_D)
        legs_a = [k.split("/")[0] for k in keys]
        earn = I.earnings_mask(legs_a, 1, 1)
        # earnings on the QQQ/index leg is not a name-specific event; skip only the stock leg (and the
        # other stock when the pair is stock/stock). For */QQQ this is legs_a only.
        legs_b = [k.split("/")[1] for k in keys]
        earn_b = I.earnings_mask(legs_b, 1, 1)
        # QQQ has no earnings row; those columns stay True
        al_E = al_core & earn & earn_b

        # Book B: ML gate on the Live-29 universe (purged walk-forward)
        # ml_gate expects a packed U with one column per key in `keys_29` and a "P" later via ml_mask
        keys_29 = [k for k in keys if k in mask_29]
        sel = np.array([kidx[k] for k in keys_29])
        U29 = {c: np.ascontiguousarray(U[c][:, sel] if U[c].ndim == 2 else U[c][sel])
               for c in ("A", "B", "Z", "hl", "qa", "qb", "tm3", "tm6", "fin")}
        U29["cA"], U29["cB"] = U["cA"][sel], U["cB"][sel]
        U29["tm"] = U29["tm3"]
        print("training ML gate…", flush=True)
        P, ml_name, n_ml = W.ml_gate(U29, keys_29, pool)
        U29["P"] = P
        print(f"ML {ml_name} on {n_ml} labelled signals", flush=True)
    ml_ok = W.ml_mask(U29, 0.5)
    al_B = np.zeros(U["Z"].shape, bool)
    al_B[:, sel] = al_29[:, sel] & ml_ok

    start = D.oos0
    books_h = {
        "Live · core 17": (al_core, LIVE_STOPS["z_stop"], U["tm3"]),
        "Live-29 (core+scanner)": (al_29, LIVE_STOPS["z_stop"], U["tm3"]),
        "A (z-stop 5 + 6× HL)": (al_29, ASTOPS["z_stop"], U["tm6"]),
        "B (ML filter p≥0.5)": (al_B, LIVE_STOPS["z_stop"], U["tm3"]),
        "D (strict liquidity+quality)": (al_D, LIVE_STOPS["z_stop"], U["tm3"]),
        "E (Live + earnings ±1 session)": (al_E, LIVE_STOPS["z_stop"], U["tm3"]),
    }
    sim = {}
    for nm, (al, zs, tm) in books_h.items():
        p, T = run(U, al, zs, tm, start)
        sim[nm] = (p, T)
        print(f"{nm:40s} trades {len(T[(T.entry>=start)])} net {p[start:].sum():+.1f}", flush=True)

    # -------- book C on 30m, Live-29 pair set, A-stops, same per-name costs
    hourly = MF.load_hourly()
    H = MF.P(hourly, 60)
    px30 = MF.load_px(30, hourly)
    Cpanel = MF.P(px30, 30)
    # map the hourly live-29 mask onto 30m (causal: last hourly flag)
    scan_hmask = {k: mask_29[k] for k in keys_29}
    # hourly mask is on D.idx, which may be a subset of H.idx; rebuild on H if needed
    if len(H.idx) != D.n or not H.idx.equals(D.idx):
        # project D-masks onto H.idx
        def proj(m):
            return MF.map_mask(D.idx, m, H.idx)
        scan_hmask = {k: proj(mask_29[k]) for k in keys_29}
        H_for_map, h_idx = H, H.idx
    else:
        H_for_map, h_idx = H, H.idx
    hl_cache = {}
    UC, ckeys = MF.build_universe(Cpanel, keys_29, scan_hmask, H_for_map, MF.L0 * 2, MF.W0 * 2, hl_cache)
    UC["cA"] = np.ascontiguousarray([I.cost_frac(k.split("/")[0], LIQ) for k in ckeys])
    UC["cB"] = np.ascontiguousarray([I.cost_frac(k.split("/")[1], LIQ) for k in ckeys])
    UC["tm"] = np.ascontiguousarray(np.column_stack([
        np.where(np.isfinite(UC["hl"][:, j]), np.clip(np.rint(ASTOPS["tk"] * UC["hl"][:, j] * Cpanel.scale), 1, 1e9), 0)
        for j in range(len(ckeys))
    ]))
    c_start = int(Cpanel.idx.searchsorted(Cpanel.idx[0]))
    # first bar we allow is after scaled lookbacks are warm, and not before the 30m start
    warm = max(c_start, MF.L0 * 2 + 2)
    # run simx on the 30m panel (I.run_sim is wired to M.D)
    nC, KC = UC["Z"].shape
    ZIN = np.ascontiguousarray(np.broadcast_to(np.asarray(ASTOPS["z_in"], float), (nC, KC)))
    alC = np.ascontiguousarray(UC["al"].copy()); alC[:warm] = False
    pnlC, trC = I.simx(UC["A"], UC["B"], np.ascontiguousarray(UC["Z"]), alC, UC["tm"], UC["qa"], UC["qb"],
                       Cpanel.ty, max(warm - 1, 1), nC, ZIN, ASTOPS["z_out"], ASTOPS["z_stop"],
                       UC["cA"], UC["cB"], I.FUND[0], I.FUND[1], USD_STOP, MAX_OPEN, np.ones((nC, KC)))
    pC, TC = pnlC.sum(1), pd.DataFrame(trC, columns=I.TCOLS)
    # daily stats on the 30m calendar
    def stats_panel(panel, p, T, a, b, sr0):
        T = T[(T.entry >= a) & (T.entry < b)].copy()
        d = panel.daily(p, a, b)
        d = d[np.isin(np.arange(len(d)), np.unique(panel.day[a:b] - panel.day[a]))] if b > a else d
        sr = float(d.mean() / d.std()) if len(d) and d.std() > 0 else 0.0
        w, l = T.pnl[T.pnl > 0], T.pnl[T.pnl <= 0]
        n = len(T)
        net = float(p[a:b].sum())
        dd = float(S.max_drawdown(p[a:b])) if b > a else 0.0
        st = dict(trades=n, net=round(net, 2), max_dd=round(dd, 2),
                  win_pct=round(100 * len(w) / n, 1) if n else 0.0,
                  pf=round(float(w.sum() / -l.sum()), 2) if len(l) and l.sum() < 0 else None,
                  avg_trade=round(float(T.pnl.mean()), 2) if n else 0.0,
                  sharpe=round(sr * math.sqrt(M.ANN), 2),
                  ret_pct=round(100.0 * net / CAPITAL, 2),
                  calmar=round(net / -dd, 2) if dd < 0 else None,
                  dsr=round(psr(d, sr0), 3) if sr0 is not None and len(d) else None,
                  oos_days=int(len(d)))
        return st

    a12 = int(D.idx.searchsorted(pd.Timestamp("2025-12-01", tz=D.idx.tz)))
    # common window: first 30m bar to last timestamp that exists on both panels, at/before 60m end
    c0_ts, c1_ts = Cpanel.idx[warm], min(Cpanel.idx[-1], D.idx[-1])
    aC_h = int(D.idx.searchsorted(c0_ts))
    bC_h = int(D.idx.searchsorted(c1_ts, side="right"))
    aC = warm
    bC = int(Cpanel.idx.searchsorted(c1_ts, side="right"))

    def window_rows(a, b):
        rows = {nm: stats_of(p, T, a, b, sr0) for nm, (p, T) in sim.items()}
        return rows

    rows_oos = window_rows(D.oos0, D.n)
    rows_12 = window_rows(a12, D.n)
    rows_cm = window_rows(aC_h, bC_h)
    rows_cm["C (30m + A-stops)"] = stats_panel(Cpanel, pC, TC, aC, bC, sr0)

    rank_oos, order_oos = rank_rows(rows_oos)
    rank_12, order_12 = rank_rows(rows_12)
    rank_cm, order_cm = rank_rows(rows_cm)

    generated = time.strftime("%Y-%m-%d %H:%M IST")
    out = dict(
        generated=generated,
        window=[str(D.idx[D.oos0]), str(D.idx[-1])],
        last12_start=str(D.idx[a12]),
        oos_days=int(len(np.unique(D.day[D.oos0:D.n]))),
        c_window=[str(Cpanel.idx[aC]), str(Cpanel.idx[min(bC, Cpanel.n) - 1])],
        c_days=int(len(np.unique(Cpanel.day[aC:bC]))),
        n_trials=n_trials, prior_trials=PRIOR_TRIALS, sr0_per_day=sr0,
        capital=CAPITAL, costs=dict(taker_bps=I.TAKER_BPS, min_slip_bps=I.MIN_SLIP_BPS,
                                    fund_long=I.FUND[0], fund_short=I.FUND[1], source="hl_l2_snapshot impact500_bps"),
        universe=dict(hl_with_history=len(hl_syms), live_gate=sorted(live_u), strict_gate=sorted(strict_u),
                      n_core=len(core), n_live29=len(mask_29), n_D=len(mask_D)),
        ml=dict(model=ml_name, n_signals=n_ml, threshold=0.5),
        rank_method="average rank of net, Sharpe, max DD (shallower better), win %, PF; equal weights",
        oos=dict(rows=rows_oos, rank=rank_oos, order=order_oos),
        last12=dict(rows=rows_12, rank=rank_12, order=order_12),
        common=dict(rows=rows_cm, rank=rank_cm, order=order_cm),
        elapsed_s=round(time.time() - t0, 1),
    )
    out["verdict"] = verdict_text(out["oos"], out["last12"], out["common"])
    json.dump(M._clean(out), open(ROOT / "results/statarb_rank.json", "w"), indent=1)
    write_md(out)
    print("full OOS", order_oos)
    for n in order_oos:
        st = rows_oos[n]
        print(f"  {rank_oos[n]['place']} {n:36s} wr {st['win_pct']:5.1f} net {st['net']:+8.2f} dd {st['max_dd']:8.2f} "
              f"pf {st['pf']} sh {st['sharpe']} cal {st['calmar']} rank {rank_oos[n]['avg']}")
    print("common", order_cm)
    print(f"done {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()
