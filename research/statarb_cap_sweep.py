"""Max-open-pairs sweep for the live stat-arb rule (research only; live config untouched).

Same OOS setup as the live rule: 60m bars, OOS 2024-07-01 .. 2026-11-27, taker 4.5 bp + slip 3 bp per leg
per side, funding long -6.5%/yr short +3%/yr, signal rule = START_RULE (unchanged), fills next bar.
Universes: core17 (17 QQQ pairs, = live) and core+scan (core + walk-forward scanner pairs, as in
research/statarb_scan_bt.py). Caps: 8, 10, 12, 14, 17, none.
Risk variants (all pre-set, nothing tuned on this data):
  base  $150 stop per pair, nothing else (= the published backtest)
  a     $150 stop + daily loss kill $150*cap/8 + max gross $12,000*cap/8 (live limits scaled with the cap)
  b1    fixed risk budget by SIZE: every trade size x 8/cap (fractional shares), stop $150*8/cap
  b2    fixed risk budget by STOP: full size, stop $150*8/cap
  c     $150 stop + portfolio drawdown brake: new entries at HALF size (and half $ stop) while OOS equity is
        >= $250 below its peak, back to full size once the drawdown is under $125. (A hard "no new entries"
        brake was tried first and dead-locks: with no trades equity can never recover, so it never releases.)
Reported: net, max DD, win %, PF, Sharpe, DSR (all earlier trials + these cells), trades, signals missed
because of the cap (and of gross / kill / brake), concurrency and overlap of positions.
    -> results/statarb_cap_sweep.json"""
from __future__ import annotations

import json
import math
import multiprocessing as mp
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from numba import njit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import statarb_v2 as M  # noqa: E402
from spreadgrid import statarb2 as S  # noqa: E402
from spreadgrid import statarb_scan as SC  # noqa: E402
import statarb_scan_bt as SB  # noqa: E402

CAPS = (8, 10, 12, 14, 17, 0)
VARIANTS = ("base", "a", "b1", "b2", "c")
STOP, KILL, GROSS, BRAKE, BRAKE_REL = 150.0, 150.0, 12000.0, 250.0, 125.0
PRIOR_TRIALS = 34560


@njit(cache=True)
def sim(A, B, Z, allow, tmax, QA, QB, ty, day, start, end, z_in, z_out, z_stop, cost, f_long, f_short,
        usd_stop, max_open, kill, max_gross, brake, brake_rel):
    n, K = A.shape
    pnl = np.zeros((n, K)); ent = np.full((n, K), -1, np.int64)
    tr = np.zeros((n * K // 2 + 4, 12)); nt = 0
    side = np.zeros(K); qa = np.zeros(K); qb = np.zeros(K)
    t_in = np.zeros(K, np.int64); tm = np.zeros(K, np.int64); acc = np.zeros(K); acca = np.zeros(K); ze = np.zeros(K)
    pend = np.zeros(K, np.int64); pend_t = np.zeros(K, np.int64); pend_r = np.zeros(K, np.int64)
    cool = np.zeros(K, np.bool_); mult = np.ones(K); order = np.zeros(K, np.int64)
    lastblk = np.full((4, K), -9, np.int64)       # reasons: 0 cap, 1 gross, 2 kill/day halt, 3 dd brake
    miss = np.zeros(4, np.int64); late = np.zeros(4, np.int64)
    eq = 0.0; peak = 0.0; braked = False; dpnl = 0.0; cur_day = -1; halted = False
    for t in range(max(start, 1), end):
        last = t == end - 1
        if day[t] != cur_day:
            cur_day = day[t]; dpnl = 0.0; halted = False
        nopen = 0; bar = 0.0
        for k in range(K):
            if side[k] != 0:
                dts = ty[t] - ty[t - 1]
                ga = qa[k] * (A[t, k] - A[t - 1, k]) - (f_long if qa[k] > 0 else -f_short) * abs(qa[k]) * A[t - 1, k] * dts
                gb = qb[k] * (B[t, k] - B[t - 1, k]) - (f_long if qb[k] > 0 else -f_short) * abs(qb[k]) * B[t - 1, k] * dts
                pnl[t, k] += ga + gb; bar += ga + gb; ent[t, k] = t_in[k]; acc[k] += ga + gb; acca[k] += ga
            if pend[k] != 0 and t >= pend_t[k] + 1:
                if pend[k] == 9:
                    c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                    pnl[t, k] -= c; bar -= c; acc[k] -= c; ent[t, k] = t_in[k]; acca[k] -= cost * abs(qa[k]) * A[t, k]
                    tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]; tr[nt, 4] = pend_r[k]
                    tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 7] = acca[k]; tr[nt, 8] = acc[k] - acca[k]
                    tr[nt, 9] = qa[k]; tr[nt, 10] = qb[k]; tr[nt, 11] = k; nt += 1
                    side[k] = 0; qa[k] = 0; qb[k] = 0
                elif side[k] == 0 and not last:
                    s = pend[k]; j = pend_t[k]
                    qa[k] = s * QA[j, k] * mult[k]; qb[k] = -s * QB[j, k] * mult[k]
                    if np.isfinite(qa[k]) and np.isfinite(qb[k]) and qa[k] != 0:
                        side[k] = s; t_in[k] = t; tm[k] = tmax[j, k]
                        c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                        acc[k] = -c; acca[k] = -cost * abs(qa[k]) * A[t, k]; pnl[t, k] -= c; bar -= c; ent[t, k] = t
                    else:
                        qa[k] = 0; qb[k] = 0
                pend[k] = 0
            if last and side[k] != 0:
                c = cost * (abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k])
                pnl[t, k] -= c; bar -= c; acc[k] -= c; ent[t, k] = t_in[k]
                tr[nt, 0] = t_in[k]; tr[nt, 1] = t; tr[nt, 2] = side[k]; tr[nt, 3] = acc[k]; tr[nt, 4] = 4
                tr[nt, 5] = t - t_in[k]; tr[nt, 6] = ze[k]; tr[nt, 7] = acca[k]; tr[nt, 8] = acc[k] - acca[k]
                tr[nt, 9] = qa[k]; tr[nt, 10] = qb[k]; tr[nt, 11] = k; nt += 1
                side[k] = 0
            if side[k] != 0 or (pend[k] != 0 and pend[k] != 9):
                nopen += 1
        if last:
            break
        eq += bar; dpnl += bar
        if eq > peak:
            peak = eq
        if brake > 0:
            if peak - eq >= brake:
                braked = True
            elif peak - eq <= brake_rel:
                braked = False
        if kill > 0 and dpnl <= -kill and not halted:      # daily loss kill: flatten, no entries today
            halted = True
            for k in range(K):
                if side[k] != 0 and pend[k] == 0:
                    pend[k] = 9; pend_t[k] = t; pend_r[k] = 6; cool[k] = True
        for k in range(K):
            zt = Z[t, k]
            if not np.isfinite(zt):
                continue
            if cool[k] and abs(zt) < z_in:
                cool[k] = False
            if side[k] != 0 and pend[k] == 0:
                r = 0
                if (side[k] == 1 and zt >= -z_out) or (side[k] == -1 and zt <= z_out):
                    r = 1
                elif z_stop > 0 and abs(zt) >= z_stop:
                    r = 2
                elif usd_stop > 0 and acc[k] <= -usd_stop * mult[k]:
                    r = 5
                elif tm[k] > 0 and t - t_in[k] >= tm[k]:
                    r = 3
                if r:
                    pend[k] = 9; pend_t[k] = t; pend_r[k] = r
                    if r == 2 or r == 5:
                        cool[k] = True
        gross = 0.0
        for k in range(K):
            if side[k] != 0:
                gross += abs(qa[k]) * A[t, k] + abs(qb[k]) * B[t, k]
        for k in range(K):
            order[k] = k
        for i in range(1, K):
            j = i
            while j > 0:
                za = Z[t, order[j]]; zb = Z[t, order[j - 1]]
                va = abs(za) if np.isfinite(za) else -1.0
                vb = abs(zb) if np.isfinite(zb) else -1.0
                if va > vb:
                    tmp = order[j]; order[j] = order[j - 1]; order[j - 1] = tmp; j -= 1
                else:
                    break
        for i in range(K):
            k = order[i]
            zt = Z[t, k]
            if not np.isfinite(zt) or side[k] != 0 or pend[k] != 0:
                continue
            want = 1 if zt <= -z_in else (-1 if zt >= z_in else 0)
            if want == 0 or cool[k] or not allow[t, k]:
                continue
            why = -1
            add = abs(QA[t, k]) * A[t, k] + abs(QB[t, k]) * B[t, k]
            if halted:
                why = 2
            elif max_open > 0 and nopen >= max_open:
                why = 0
            elif max_gross > 0 and gross + add > max_gross:
                why = 1
            if why >= 0:
                if lastblk[why, k] != t - 1:
                    miss[why] += 1
                lastblk[why, k] = t
                continue
            for r in range(4):
                if lastblk[r, k] == t - 1:
                    late[r] += 1
            mult[k] = 0.5 if braked else 1.0
            if braked and lastblk[3, k] != t - 1:
                miss[3] += 1                       # entries taken at half size because of the brake
            if braked:
                lastblk[3, k] = t
            pend[k] = want; pend_t[k] = t; ze[k] = zt
            nopen += 1; gross += add * mult[k]
    return pnl, ent, tr[:nt], miss, late


def build_core():
    v = M.START_RULE
    cols = {k: [] for k in ("A", "B", "Z", "al", "tm", "qa", "qb")}
    pairs = M.universe("qqq")
    for p in pairs:
        A, B, sig, hl, allow, mode, vs = M.pair_inputs(p, "shares")
        bb, z = sig[(v["beta"], v["L"])]
        qa, qb = M.size_arrays(A, B, bb, mode, vs)
        al = allow[v["filt"]].copy()
        for k, x in zip(cols, (A, B, z, al, S.tmax_from_hl(hl[v["beta"]], v["tk"], v["L"]), qa, qb)):
            cols[k].append(x)
    return {k: np.column_stack(x) for k, x in cols.items()}, [M.pid(p) for p in pairs]


def build_core_scan():
    D = M.D
    syms, _ = SB.liquid_universe(D.px)
    LP = {s: np.log(D.px[s].astype(float).ffill(limit=3).to_numpy()) for s in syms}
    SB._G.update(LP=LP, rules=SC.RULES)
    times = list(range(D.oos0, D.n, SB.EVERY))
    with mp.get_context("fork").Pool(7) as pool:
        scans = dict(pool.imap_unordered(SB._scan_job, times, chunksize=4))
    core = {M.pid(p) for p in M.universe("qqq")}
    active, mask = {k: dict(a=k.split("/")[0], b="QQQ") for k in core}, {}
    for i, t in enumerate(times):
        t1 = times[i + 1] if i + 1 < len(times) else D.n
        lp = {s: LP[s][t - SC.RULES["win"]:t] for s in LP}
        active, _, _ = SC.update_active(active, scans[t], lp, core)
        for k in active:
            mask.setdefault(k, np.zeros(D.n, bool))[t:t1] = True
    keys = sorted(mask)
    v = M.START_RULE
    cols = {k: [] for k in ("A", "B", "Z", "al", "tm", "qa", "qb")}
    for k in keys:
        a, b = k.split("/")
        A = D.px[a].astype(float).ffill().to_numpy(); B = D.px[b].astype(float).ffill().to_numpy()
        x, y = np.log(A), np.log(B)
        beta = S.BETA_FN[v["beta"]](x, y, S.BETA_W[v["beta"]])
        z = S.zscore(x, y, beta, v["L"])
        hl = S.rolling_half_life(x, y, beta)
        qa, qb = S.shares_for("shares" if b == "QQQ" else "dollar", A, B, beta, 1000.0)
        al = mask[k] & D.allow_bond & np.isfinite(A) & np.isfinite(B)
        for c, arr in zip(cols, (A, B, z, al, S.tmax_from_hl(hl, v["tk"], v["L"]), qa, qb)):
            cols[c].append(arr)
    return {k: np.column_stack(x) for k, x in cols.items()}, keys


def overlap(pnl, ent, T, keys, a):
    open_ = (ent[a:] >= 0)
    nopen = open_.sum(1)
    busy = nopen[nopen > 0]
    # same-bet share: bars with >= 2 open QQQ-pair positions whose QQQ legs all point the same way
    qside = np.zeros_like(pnl[a:])
    for r in T.itertuples():
        if keys[int(r.k)].endswith("/QQQ"):
            qside[int(r.entry) - a:int(r.exit) - a + 1, int(r.k)] = np.sign(r.qb)
    nq = (qside != 0).sum(1)
    same = (np.abs(qside.sum(1)) == nq) & (nq >= 2)
    # pairwise correlation of daily P&L between pairs, on days both held a position
    dd = pd.DataFrame(pnl[a:], index=M.D.day[a:]).groupby(level=0).sum()
    held = pd.DataFrame(open_, index=M.D.day[a:]).groupby(level=0).max()
    cs = []
    for i in range(dd.shape[1]):
        for j in range(i + 1, dd.shape[1]):
            m = (held[i] & held[j]).to_numpy()
            if m.sum() >= 20:
                x, y = dd[i].to_numpy()[m], dd[j].to_numpy()[m]
                if x.std() > 0 and y.std() > 0:
                    cs.append(np.corrcoef(x, y)[0, 1])
    rho = float(np.mean(cs)) if cs else float("nan")
    navg = float(busy.mean()) if len(busy) else 0.0
    return dict(avg_open=round(navg, 2), p95_open=int(np.percentile(nopen, 95)), max_open_seen=int(nopen.max()),
                pct_bars_ge8=round(100 * float((nopen >= 8).mean()), 1),
                same_qqq_side_pct=round(100 * float(same.sum() / max(1, (nq >= 2).sum())), 1),
                avg_pair_corr=round(rho, 2), pairs_corr_n=len(cs),
                effective_bets=round(navg / (1 + (navg - 1) * rho), 2) if navg > 0 and rho == rho else None)


def run(U, keys, cap, var):
    D = M.D
    a = D.oos0
    capn = cap or len(keys)
    f = 8 / capn if cap else 8 / min(len(keys), 17)
    qa, qb, stop, kill, gross, brake = U["qa"], U["qb"], STOP, 0.0, 0.0, 0.0
    if var == "a":
        kill, gross = KILL * capn / 8, GROSS * capn / 8
    elif var == "b1":
        qa, qb, stop = qa * f, qb * f, STOP * f
    elif var == "b2":
        stop = STOP * f
    elif var == "c":
        brake = BRAKE
    al = U["al"].copy(); al[:a] = False
    v = M.START_RULE
    c = M.COST
    pnl, ent, tr, miss, late = sim(U["A"], U["B"], U["Z"], al, U["tm"], qa, qb, D.ty, D.day.astype(np.int64),
                                   a - 1, D.n, v["z_in"], v["z_out"], v["z_stop"], (c["taker_bps"] + c["slip_bps"]) * 1e-4,
                                   c["fund_long"], c["fund_short"], stop, cap, kill, gross, brake, BRAKE_REL)
    T = pd.DataFrame(tr, columns=S.TCOLS)
    return pnl, ent, T, miss, late


def main():
    t0 = time.time()
    M.D = M.Data()
    r = json.load(open(ROOT / "results/statarb_v2.json"))
    fam_sr = [f["sharpe"] / np.sqrt(M.ANN) for f in r["families"]]
    n_cells = 2 * len(CAPS) * len(VARIANTS)
    trials = PRIOR_TRIALS + n_cells
    out = {"setup": __doc__.split("Reported")[0], "caps": CAPS, "variants": VARIANTS, "trials": trials, "rows": []}
    for uname, (U, keys) in (("core17", build_core()), ("core+scan", build_core_scan())):
        print(uname, len(keys), "pairs", f"{time.time() - t0:.0f}s", flush=True)
        for var in VARIANTS:
            for cap in CAPS:
                pnl, ent, T, miss, late = run(U, keys, cap, var)
                p = pnl.sum(1)
                st = M.stats(p, T)
                d = M.D.daily(p, M.D.oos0)
                st["dsr"] = round(M.psr(d, M.dsr_sr0(fam_sr, trials)), 3)
                row = dict(universe=uname, variant=var, cap=cap or "none",
                           **{k: st[k] for k in ("net", "max_dd", "win_pct", "pf", "sharpe", "dsr", "trades", "calmar")},
                           worst_day=round(float(d.min()), 2),
                           missed_cap=int(miss[0]), missed_gross=int(miss[1]), missed_kill=int(miss[2]), half_size_entries_brake=int(miss[3]),
                           filled_late_after_cap=int(late[0]), kills=int((T.reason == 6).sum()), usd_stops=int((T.reason == 5).sum()),
                           **overlap(pnl, ent, T, keys, M.D.oos0))
                out["rows"].append(row)
                print({k: row[k] for k in ("universe", "variant", "cap", "net", "max_dd", "win_pct", "pf", "sharpe", "dsr",
                                           "trades", "missed_cap", "avg_open", "avg_pair_corr", "same_qqq_side_pct")}, flush=True)
    json.dump(M._clean(out), open(ROOT / "results/statarb_cap_sweep.json", "w"), indent=1)
    print(f"done {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
