"""Tests for the stat-arb module (spreadgrid/statarb.py). Reference values from statsmodels 0.15."""
import math

import numpy as np
import pandas as pd
import pytest

from spreadgrid.statarb import (SACosts, SAParams, adf_stat, beta_kalman, beta_ols, engle_granger, half_life,
                                hurst, mackinnon_p, max_drawdown, simulate, zscore)

NOCOST = SACosts(taker_bps=0, slip_bps=0, fund_long=0, fund_short=0)


def test_adf_matches_statsmodels():
    rng = np.random.default_rng(42)
    s = np.cumsum(rng.normal(size=400)) * 0.1 + rng.normal(size=400)
    st, lag = adf_stat(s)
    assert lag == 6
    assert st == pytest.approx(-4.596859938408442, abs=1e-6)
    assert mackinnon_p(st, 1) == pytest.approx(0.00013090201801711145, rel=1e-4)
    y = np.cumsum(rng.normal(size=600))
    e = np.zeros(600)
    for i in range(1, 600):
        e[i] = 0.95 * e[i - 1] + rng.normal()
    eg = engle_granger(1.3 * y + e, y)
    assert eg["stat"] == pytest.approx(-4.020210426542309, abs=0.01)   # statsmodels uses a no-constant ADF on the residual
    assert eg["p"] == pytest.approx(0.006718853746093509, abs=2e-3)
    assert 1.0 < eg["beta"] < 1.8


def test_random_walk_not_cointegrated():
    rng = np.random.default_rng(1)
    x, y = np.cumsum(rng.normal(size=800)), np.cumsum(rng.normal(size=800))
    assert engle_granger(x, y)["p"] > 0.1


def test_half_life_and_hurst():
    rng = np.random.default_rng(3)
    s = np.zeros(20000)
    for i in range(1, len(s)):
        s[i] = 0.9 * s[i - 1] + rng.normal()
    assert half_life(s) == pytest.approx(math.log(2) / -math.log(0.9), rel=0.1)
    assert hurst(s) < 0.3
    assert hurst(np.cumsum(rng.normal(size=20000))) == pytest.approx(0.5, abs=0.08)
    assert half_life(np.cumsum(rng.normal(size=5000)) + np.arange(5000) * 0.01) > 100


def test_betas_recover_truth():
    rng = np.random.default_rng(5)
    ry = rng.normal(0, 0.01, 3000)
    rx = 2.0 * ry + rng.normal(0, 0.01, 3000)
    x, y = np.cumsum(rx), np.cumsum(ry)
    assert np.nanmean(beta_ols(x, y, 200)[-500:]) == pytest.approx(2.0, abs=0.1)
    assert np.nanmean(beta_kalman(x, y, 200)[-500:]) == pytest.approx(2.0, abs=0.15)


def test_zscore_is_causal_and_beta_consistent():
    rng = np.random.default_rng(7)
    y = np.cumsum(rng.normal(0, 0.01, 500)) + 6
    x = 1.5 * y + rng.normal(0, 0.01, 500)
    b = beta_ols(x, y, 60)
    z = zscore(x, y, b, 40)
    x2 = x.copy()
    x2[400:] += 1.0                               # change the future
    z2 = zscore(x2, y, beta_ols(x2, y, 60), 40)
    np.testing.assert_allclose(z[:400], z2[:400], equal_nan=True)
    # with constant beta, z equals the plain rolling z of s = x - b y
    bc = np.full(500, 1.5)
    s = pd.Series(x - 1.5 * y)
    ref = ((s - s.rolling(40, min_periods=20).mean()) / s.rolling(40, min_periods=20).std()).to_numpy()
    np.testing.assert_allclose(zscore(x, y, bc, 40)[100:], ref[100:], rtol=1e-6)


def _toy():
    n = 10
    P = np.array([100, 100, 98, 97, 99, 101, 102, 102, 103, 104], float)
    Q = np.array([600, 600, 601, 600, 602, 603, 603, 604, 604, 605], float)
    z = np.array([0, 0, -2.5, -2.6, -1.0, 0.1, 0.2, 0.0, 0.0, 0.0])
    return n, P, Q, z


def test_sim_entry_exit_next_bar_and_leg_split():
    n, P, Q, z = _toy()
    ty = np.arange(n) / 365.0
    p = SAParams(z_in=2.0, z_out=0.0, z_stop=4.0)
    pnl, ps, pq, T = simulate(P, Q, z, np.ones(n), None, ty, p, NOCOST)
    assert len(T) == 1
    t = T.iloc[0]
    assert (t.entry, t.exit, t.side, t.reason) == (3, 6, 1, 1)       # signal bar 2 -> fill 3; exit sig 5 -> fill 6
    assert t.pnl_stock == pytest.approx(P[6] - P[3])
    assert t.pnl_qqq == pytest.approx(-(Q[6] - Q[3]))
    assert pnl.sum() == pytest.approx(t.pnl) and ps.sum() + pq.sum() == pytest.approx(pnl.sum())


def test_sim_costs_and_funding():
    n, P, Q, z = _toy()
    ty = np.arange(n) / 365.0
    c = SACosts()
    pnl, ps, pq, T = simulate(P, Q, z, np.ones(n), None, ty, SAParams(z_in=2.0), c)
    gross = (P[6] - P[3]) - (Q[6] - Q[3])
    cost = c.per_side * (P[3] + Q[3] + P[6] + Q[6])
    fund = sum(-0.065 * P[k] / 365 + 0.03 * Q[k] / 365 for k in range(3, 6))
    assert T.pnl.iloc[0] == pytest.approx(gross - cost + fund)


def test_sim_stop_cooldown_and_flat_at_end():
    n = 12
    P = np.full(n, 100.0); Q = np.full(n, 600.0)
    z = np.array([0, 2.2, 2.5, 4.5, 3.0, 2.5, 1.0, 2.5, 2.6, 2.7, 2.8, 2.9])
    pnl, ps, pq, T = simulate(P, Q, z, np.ones(n), None, np.arange(n) / 365, SAParams(z_in=2.0, z_stop=4.0), NOCOST)
    assert list(T.reason) == [2, 4]               # z stop, then (after |z| fell below z_in) re-entry closed at end
    assert T.side.tolist() == [-1, -1]
    assert T.entry.iloc[1] == 8                   # no re-entry at bars 4-5 (cool-down), signal at 7 -> fill 8
    assert T.exit.iloc[-1] == n - 1


def test_sim_time_stop_and_window():
    n = 30
    P = np.full(n, 100.0); Q = np.full(n, 600.0)
    z = np.full(n, -2.5)
    _, _, _, T = simulate(P, Q, z, np.ones(n), None, np.arange(n) / 365, SAParams(z_in=2.0, z_stop=0, t_max=5),
                          NOCOST, start=10, end=20)
    assert T.entry.min() >= 11 and T.exit.max() <= 19
    assert T.reason.iloc[0] == 3 and T.bars.iloc[0] == 6     # decided after 5 bars, filled next bar


def test_beta_sizing():
    n, P, Q, z = _toy()
    _, _, _, T = simulate(P, Q, z, np.full(n, 2.0), None, np.arange(n) / 365, SAParams(z_in=2.0, sizing="beta"), NOCOST)
    assert T.sh_q.iloc[0] == pytest.approx(-2.0)
    assert T.sh_t.iloc[0] * P[3] == pytest.approx(Q[3])


def test_regime_blocks_entries():
    n, P, Q, z = _toy()
    _, _, _, T = simulate(P, Q, z, np.ones(n), np.zeros(n, bool), np.arange(n) / 365, SAParams(z_in=2.0), NOCOST)
    assert len(T) == 0


def test_max_drawdown():
    assert max_drawdown(np.array([1.0, -3.0, 1.0, 2.0])) == pytest.approx(-3.0)


def test_delay_zero_fills_on_signal_bar():
    n, P, Q, z = _toy()
    _, _, _, T = simulate(P, Q, z, np.ones(n), None, np.arange(n) / 365, SAParams(z_in=2.0, delay=0), NOCOST)
    t = T.iloc[0]
    assert (t.entry, t.exit) == (2, 5)
    assert t.pnl == pytest.approx((P[5] - P[2]) - (Q[5] - Q[2]))
