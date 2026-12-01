"""Continuous pair scanner for stat-arb v2 (PAPER ONLY), shared by the backtest and the live engine.

Every scan, on the trailing WIN bars (no look-ahead: only bars up to the scan time):
  1. universe   liquid US-stock perps (+ QQQ); ETFs and non-US names are excluded; TLT is never traded
  2. candidates every stock-vs-QQQ and stock-vs-stock pair with log-return correlation >= MIN_CORR
                (leg A = the more volatile leg; QQQ is always leg B)
  3. tests      Engle-Granger p (MacKinnon), OU half-life of the EG residual, Hurst of the residual,
                current residual z
  4. qualify    p <= MAX_P, HL in [HL_MIN, HL_MAX] bars, Hurst < MAX_HURST
  5. score      -log10(p) + 0.3 * min(|z_resid|, 3)   (more cointegrated first, a little credit for a live dislocation)
  6. activate   best scores first, up to MAX_ACTIVE pairs, at most MAX_PER_TICKER pairs per stock and
                MAX_QQQ pairs on QQQ; core pairs (config) are always active and count toward the caps
  7. retire     an active scanner pair is retired when p > RETIRE_P, HL > RETIRE_HL, Hurst >= RETIRE_HURST
                or corr < RETIRE_CORR (hysteresis vs the entry thresholds). Retirement only blocks NEW
                entries: an open position keeps its exits and stops (never force-closed).
"""
from __future__ import annotations

import math

import numpy as np

from . import statarb2 as S
from .statarb import _adf_fixed

RULES = dict(win=900, min_corr=0.60, max_p=0.05, hl_min=5.0, hl_max=100.0, max_hurst=0.45,
             retire_p=0.20, retire_hl=200.0, retire_hurst=0.50, retire_corr=0.50,
             max_active=12, max_per_ticker=2, max_qqq=8)
EXCLUDE = {"QQQ", "TLT", "IEF", "SPY", "SNXX", "SMH", "MAGS", "EWY", "EWT", "EWJ", "EWZ", "XBI", "XLE", "IGV",
           "GDX", "URNM", "BABA", "UMC", "TSM", "ASML", "NOK", "MELI", "BIRD", "BOT", "STRC", "QNT", "SHAZ",
           "KSTR", "LYTE", "NCLD", "CBRS", "CAMBRICON", "GIGADEV", "RELIANCE", "TCNT", "XIAOMI"}
# unleveraged US-listed ETFs the live scanner may use as legs when config scanner.include_etfs is true
# (research backtests keep EXCLUDE unchanged). QQQ is always the B leg; TLT/IEF stay filter-only.
ETF_OK = {"SMH", "MAGS", "EWY", "EWT", "EWJ", "EWZ", "XBI", "XLE", "IGV", "GDX", "URNM"}


def key(a, b):
    return f"{a}/{b}"


def candidates(logpx: dict[str, np.ndarray], rules=RULES) -> list[tuple[str, str, float]]:
    """(A, B, corr) for every pair with return correlation >= min_corr on the window."""
    syms = [s for s in logpx if np.isfinite(logpx[s]).sum() >= rules["win"] * 0.8]
    if len(syms) < 2:
        return []
    R = np.column_stack([np.diff(logpx[s]) for s in syms])
    ok = np.isfinite(R).all(1)
    R = R[ok]
    if len(R) < rules["win"] // 2:
        return []
    C = np.corrcoef(R.T)
    vol = R.std(0)
    out = []
    for i in range(len(syms)):
        for j in range(i + 1, len(syms)):
            c = C[i, j]
            if not (c >= rules["min_corr"]):
                continue
            a, b = syms[i], syms[j]
            if "QQQ" in (a, b):
                a, b = (b, a) if a == "QQQ" else (a, b)
            elif vol[j] > vol[i]:
                a, b = b, a
            out.append((a, b, float(c)))
    return out


def adf_stat_fast(s: np.ndarray) -> float:
    """statarb.adf_stat (constant, AIC lag up to the Schwert maxlag, chosen lag re-fit on the full sample) with
    one design matrix and normal equations per lag instead of a fresh lstsq per lag: ~10x cheaper, same lag
    choice and t-stat to ~1e-9 (tests/test_statarb_scan_fast.py)."""
    s = np.asarray(s, float)
    s = s[np.isfinite(s)]
    n = len(s)
    if n < 20:
        return float("nan")
    maxlag = max(0, min(int(math.ceil(12 * (n / 100) ** 0.25)), n // 4))
    ds = np.diff(s)
    nobs = len(ds) - maxlag
    yv = ds[maxlag:]
    X = np.column_stack([s[maxlag:-1], np.ones(nobs)] + [ds[maxlag - i:-i] for i in range(1, maxlag + 1)])
    G, gy, yy = X.T @ X, X.T @ yv, float(yv @ yv)
    best_aic, best_t, best_p = np.inf, float("nan"), 0
    for p in range(maxlag + 1):
        k = p + 2
        try:
            Gi = np.linalg.inv(G[:k, :k])
        except np.linalg.LinAlgError:
            continue
        coef = Gi @ gy[:k]
        ssr = max(yy - float(coef @ gy[:k]), 1e-300)
        aic = nobs * math.log(ssr / nobs) + 2 * k
        if aic < best_aic:
            best_aic, best_p = aic, p
            best_t = coef[0] / math.sqrt(ssr / (nobs - k) * Gi[0, 0])
    if best_p < maxlag:
        return _adf_fixed(s, best_p)      # re-estimate the chosen lag on the full sample (as statarb.adf_stat)
    return float(best_t)


def test_pair(xa: np.ndarray, xb: np.ndarray, rules=RULES) -> dict | None:
    """EG p, half-life, Hurst, beta, z. The ADF step (~95% of the cost) is skipped when the OLS residual's
    half-life or Hurst already fails the RETIRE thresholds: such a pair can neither qualify nor stay active,
    so every scanner decision is identical (p is reported as 1.0, pre=True)."""
    m = np.isfinite(xa) & np.isfinite(xb)
    if m.sum() < 200:
        return None
    x, y = np.asarray(xa, float)[m], np.asarray(xb, float)[m]
    X = np.column_stack([np.ones(len(y)), y])
    (a0, b0), *_ = np.linalg.lstsq(X, x, rcond=None)
    e = x - a0 - b0 * y
    if not len(e):
        return None
    hl = S.half_life(e)
    hu = S.hurst(e, 100)
    sd = float(np.std(e))
    zr = float(e[-1] / sd) if sd > 0 else 0.0
    if not (hl <= rules["retire_hl"]) or not (hu < rules["retire_hurst"]):
        return dict(p=1.0, hl=float(hl), hurst=float(hu), beta=float(b0), alpha=float(a0), sd=sd, z=zr,
                    score=0.3 * min(abs(zr), 3.0), pre=True)
    st = adf_stat_fast(e)
    p = float(S.mackinnon_p(st, 2))
    return dict(p=p, hl=float(hl), hurst=float(hu), beta=float(b0), alpha=float(a0), sd=sd, z=zr,
                score=-math.log10(max(p, 1e-6)) + 0.3 * min(abs(zr), 3.0))


def live_z(cands: list[dict], px: dict[str, float]) -> list[float | None]:
    """Residual z of each scan candidate at live prices, vectorized: (ln A - alpha - beta ln B) / sd."""
    if not cands:
        return []
    a = np.array([px.get(c["a"], np.nan) for c in cands], float)
    b = np.array([px.get(c["b"], np.nan) for c in cands], float)
    al = np.array([c.get("alpha", np.nan) for c in cands], float)
    be = np.array([c.get("beta", np.nan) for c in cands], float)
    sd = np.array([c.get("sd", np.nan) for c in cands], float)
    with np.errstate(all="ignore"):
        z = (np.log(a) - al - be * np.log(b)) / sd
    return [float(v) if np.isfinite(v) else None for v in z]


def qualifies(st, rules=RULES) -> bool:
    return bool(st and st["p"] <= rules["max_p"] and rules["hl_min"] <= st["hl"] <= rules["hl_max"]
                and st["hurst"] < rules["max_hurst"])


def degraded(st, corr, rules=RULES) -> bool:
    return bool(st is None or st["p"] > rules["retire_p"] or not (st["hl"] <= rules["retire_hl"])
                or st["hurst"] >= rules["retire_hurst"] or corr < rules["retire_corr"])


def scan(logpx: dict[str, np.ndarray], rules=RULES) -> dict[str, dict]:
    """Score every candidate pair on the trailing window. logpx arrays must already be the window."""
    out = {}
    for a, b, c in candidates(logpx, rules):
        st = test_pair(logpx[a], logpx[b], rules)
        if st:
            st.update(a=a, b=b, corr=c, qualified=qualifies(st, rules))
            out[key(a, b)] = st
    return out


def corr_of(logpx, a, b):
    ra, rb = np.diff(logpx[a]), np.diff(logpx[b])
    m = np.isfinite(ra) & np.isfinite(rb)
    return float(np.corrcoef(ra[m], rb[m])[0, 1]) if m.sum() > 50 else 0.0


def update_active(active: dict[str, dict], scores: dict[str, dict], logpx: dict, core: set[str], rules=RULES):
    """Returns (active, added, retired). active: key -> {a, b, since, score...}. Core keys are kept as-is."""
    added, retired = [], []
    for k in list(active):
        if k in core:
            continue
        info = active[k]
        st = scores.get(k)
        if st is None and info["a"] in logpx and info["b"] in logpx:     # dropped below min_corr: re-test it
            st = test_pair(logpx[info["a"]], logpx[info["b"]], rules)
            c = corr_of(logpx, info["a"], info["b"])
        else:
            c = st["corr"] if st else 0.0
        if degraded(st, c, rules):
            retired.append({**(st or {}), "key": k, "corr": c})
            del active[k]
        elif st:
            info.update({kk: st[kk] for kk in ("p", "hl", "hurst", "z", "score")})

    def count(sym):
        return sum(1 for v in active.values() if sym in (v["a"], v["b"]))
    for k, st in sorted(scores.items(), key=lambda kv: -kv[1]["score"]):
        if len(active) >= rules["max_active"] + len(core):
            break
        if k in active or not st["qualified"]:
            continue
        a, b = st["a"], st["b"]
        if count(a) >= rules["max_per_ticker"]:
            continue
        if b == "QQQ" and count("QQQ") >= rules["max_qqq"]:
            continue
        if b != "QQQ" and count(b) >= rules["max_per_ticker"]:
            continue
        active[k] = dict(a=a, b=b, **{kk: st[kk] for kk in ("p", "hl", "hurst", "z", "score", "corr")})
        added.append(k)
    return active, added, retired
