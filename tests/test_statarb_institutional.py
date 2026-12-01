"""Unit checks for research/statarb_institutional.py (synthetic data only, fast)."""
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "research"))
import statarb_institutional as I  # noqa: E402
import statarb_winrate as W  # noqa: E402


def _synthetic(n=1500, K=4, seed=0):
    rng = np.random.default_rng(seed)
    B = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, (n, 1)), 0)).repeat(K, 1)
    ou = np.zeros((n, K))
    for t in range(1, n):
        ou[t] = 0.95 * ou[t - 1] + rng.normal(0, 0.01, K)
    A = B * np.exp(ou) * np.linspace(0.5, 2, K)
    Z = (ou - ou.mean(0)) / ou.std(0)
    return A, B, Z


def test_simx_matches_live_simulator_with_flat_costs():
    A, B, Z = _synthetic()
    n, K = A.shape
    ty = np.arange(n) / (252 * 7.0)
    al = np.ones((n, K), bool)
    tm = np.full((n, K), 40, np.int64)
    qa, qb = 500 / A, 500 / B
    cost = 7.5e-4
    p1, t1 = W.sim(A, B, Z, al, tm, qa, qb, ty, 0, n, 2.0, 0.5, 4.0, cost, 0.065, 0.03, 150.0, 2, 0, 0, 0.0, 0.0, 0.0)
    ZIN = np.full((n, K), 2.0); mult = np.ones((n, K))
    p2, t2 = I.simx(A, B, Z, al, tm, qa, qb, ty, 0, n, ZIN, 0.5, 4.0, np.full(K, cost), np.full(K, cost),
                    0.065, 0.03, 150.0, 2, mult)
    assert len(t1) == len(t2) > 10
    assert abs(p1.sum() - p2.sum()) < 1e-9


def test_simx_per_leg_costs_and_size_multiplier():
    A, B, Z = _synthetic(seed=1)
    n, K = A.shape
    ty = np.arange(n) / (252 * 7.0)
    al = np.ones((n, K), bool); tm = np.full((n, K), 40, np.int64)
    qa, qb = 500 / A, 500 / B
    ZIN = np.full((n, K), 2.0)
    base = I.simx(A, B, Z, al, tm, qa, qb, ty, 0, n, ZIN, 0.5, 4.0, np.zeros(K), np.zeros(K), 0, 0, 0.0, 0, np.ones((n, K)))
    dbl = I.simx(A, B, Z, al, tm, qa, qb, ty, 0, n, ZIN, 0.5, 4.0, np.zeros(K), np.zeros(K), 0, 0, 0.0, 0, np.full((n, K), 2.0))
    assert abs(dbl[0].sum() - 2 * base[0].sum()) < 1e-6          # no costs, no stops: P&L scales with size
    hi = I.simx(A, B, Z, al, tm, qa, qb, ty, 0, n, ZIN, 0.5, 4.0, np.full(K, 1e-3), np.zeros(K), 0, 0, 0.0, 0, np.ones((n, K)))
    assert hi[0].sum() < base[0].sum()


def test_resid_scores_finds_mean_reverting_residual():
    rng = np.random.default_rng(3)
    n = 900
    rq = rng.normal(0, 0.005, n)
    ou = np.zeros(n)
    for t in range(1, n):
        ou[t] = 0.9 * ou[t - 1] + rng.normal(0, 0.004)
    r_stock = 1.5 * rq + np.diff(ou, prepend=0.0)
    R = np.column_stack([rq, r_stock, rng.normal(0, 0.003, n)]); R[0] = np.nan
    trad = np.array([False, True, False])
    Sx, HL, SG, BQ, R2, DF = I.resid_scores(R, 0, 2, trad, 0, 280, 7, 3)
    ok = np.isfinite(Sx[:, 1])
    assert ok.sum() > 400
    assert abs(np.nanmedian(BQ[:, 1]) - 1.5) < 0.15            # hedge beta recovered
    assert np.nanmedian(HL[:, 1]) < 20                         # true half-life ~6.6 bars
    corr = np.corrcoef(Sx[ok, 1], ou[ok])[0, 1]
    assert corr > 0.6                                          # s tracks the OU residual
    assert np.isnan(Sx[:, 0]).all() and np.isnan(Sx[:, 2]).all()   # factor and non-tradable columns not scored


def test_bertram_band_widens_when_costs_rise():
    class Fake:
        pass
    E = Fake()
    E.S = np.zeros((3, 2)); E.SG = np.array([[0.05, 0.05]] * 3)
    E.nA = np.full((3, 2), 500.0); E.nB = np.full((3, 2), 500.0)
    E.U = dict(cA=np.array([2e-4, 3e-3]), cB=np.array([2e-4, 3e-3]))
    z = I.EData.zin(E, dict(bertram=True, z_out=0.5))
    assert np.all(np.isfinite(z[:, 0]))
    assert np.all(z[:, 1] > z[:, 0])


def test_cost_frac_uses_measured_impact_with_floor():
    LIQ = {"AAA": 1.0, "BBB": 20.0}
    assert math.isclose(I.cost_frac("AAA", LIQ), (4.5 + 3.0) * 1e-4)
    assert math.isclose(I.cost_frac("BBB", LIQ), (4.5 + 20.0) * 1e-4)
    assert I.cost_frac("ZZZ", LIQ) > I.cost_frac("BBB", LIQ)    # unknown book is penalised
