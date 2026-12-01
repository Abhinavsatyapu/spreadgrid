"""Live closed paper trades -> retrain rows: pairing, de-duplication, weights, forward test (PAPER ONLY)."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from spreadgrid import statarb_live_data as SD

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research"))

F = {"z": 2.5, "abs_z": 2.5, "dz3": 0.4, "side": -1, "z_x_side": -2.5, "hl": 20.0, "coint_p": 0.05, "hurst": 0.4,
     "beta": 1.1, "beta_std": 0.02, "spread_vol": 0.003, "vol_regime": 1.0, "qqq_trend": 0.01, "bond_corr": -0.3,
     "hour": 10, "weekday": 1, "vs_qqq": 1, "funding_bp_day": 0.1, "dollar_imb": 0.0}


def _o(pair, ts, feats=True, side=-1):
    return {"type": "open", "ts": ts, "pair": pair, "side": side, **({"features": F} if feats else {})}


def _c(pair, ts, reason="target (z back)", pnl=10.0, side=-1):
    return {"type": "close", "ts": ts, "pair": pair, "side": side, "reason": reason, "pnl": pnl}


def test_pairs_open_with_close_and_keeps_features():
    ev = [(1, "t", _o("MU/QQQ", "2026-12-01T15:30:05+00:00")), (2, "t", _c("MU/QQQ", "2026-12-02T15:30:05+00:00", pnl=12.5)),
          (3, "t", _o("AMD/QQQ", "2026-12-01T15:30:06+00:00")), (4, "t", _c("AMD/QQQ", "2026-12-02T16:30:06+00:00", "z stop", -30.0))]
    rows, cnt = SD.pair_events("statarb_paper", ev)
    assert [(r["pair"], r["y"], r["source"], r["core"]) for r in rows] == [("MU/QQQ", 1, "live", True), ("AMD/QQQ", 0, "live", True)]
    assert rows[0]["z"] == 2.5 and rows[0]["pnl"] == 12.5 and rows[0]["side"] == -1
    assert cnt["opens"] == 2 and cnt["closes"] == 2 and cnt["closed_with_features"] == 2


def test_admin_closes_unmatched_and_missing_features_are_dropped():
    ev = [(1, "t", _o("MU/QQQ", "2026-12-01T15:30:05+00:00")), (2, "t", _c("MU/QQQ", "2026-12-01T16:00:00+00:00", "kill")),
          (3, "t", _c("AMD/QQQ", "2026-12-01T16:00:00+00:00")),                                     # close with no open
          (4, "t", _o("NVDA/QQQ", "2026-12-01T15:30:05+00:00", feats=False)), (5, "t", _c("NVDA/QQQ", "2026-12-02T15:30:05+00:00"))]
    rows, cnt = SD.pair_events("statarb_shadow_A", ev)
    assert rows == [] and cnt["admin_closes"] == 1 and cnt["unmatched_closes"] == 1 and cnt["closes"] == 3


def test_shadow_b_features_join_from_the_ml_event():
    ml = {"type": "ml", "ts": "2026-12-01T15:30:04+00:00", "pair": "MU/QQQ", "side": -1, "p": 0.9, "decision": "take", "features": F}
    ev = [(1, "t", ml), (2, "t", _o("MU/QQQ", "2026-12-01T15:30:05+00:00", feats=False)), (3, "t", _c("MU/QQQ", "2026-12-02T15:30:05+00:00"))]
    rows, _ = SD.pair_events("statarb_shadow_B", ev)
    assert len(rows) == 1 and rows[0]["source"] == "B" and rows[0]["hl"] == 20.0
    stale = dict(ml, ts="2026-12-01T10:00:00+00:00")                                  # an old ml event must not be borrowed
    rows, _ = SD.pair_events("statarb_shadow_B", [(1, "t", stale)] + ev[1:])
    assert rows == []


def test_build_collapses_duplicate_entries_and_excludes_c():
    def book(ns, feats=True):
        return [(1, "t", _o("MU/QQQ", "2026-12-01T15:30:05+00:00", feats)), (2, "t", _c("MU/QQQ", "2026-12-02T15:30:05+00:00"))]
    rows, rep = SD.build({"statarb_paper": book("p"), "statarb_shadow_A": book("A"), "statarb_shadow_B": book("B"),
                          "statarb_shadow_C": book("C")})
    assert len(rows) == 1 and rows[0]["source"] == "live" and rep["duplicates_collapsed"] == 2
    assert rep["live"]["used_for_training"] == 1 and rep["A"]["used_for_training"] == 0
    assert rep["C"]["used_for_training"] == 0 and rep["C"]["closed_with_features"] == 1 and "excluded_reason" in rep["C"]
    # a signal only a shadow took is still used
    rows, _ = SD.build({"statarb_paper": [], "statarb_shadow_A": book("A")})
    assert [r["source"] for r in rows] == ["A"]


def test_drop_rows_the_research_simulation_already_holds():
    rows = [dict(pair="MU/QQQ", side=-1, entry_ts="2026-12-01T15:30:05+00:00"),
            dict(pair="MU/QQQ", side=1, entry_ts="2026-12-01T15:30:05+00:00"),
            dict(pair="MU/QQQ", side=-1, entry_ts="2026-12-05T15:30:05+00:00")]
    rs = [("MU/QQQ", -1, datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc))]
    keep, n = SD.drop_research_overlap(rows, rs)
    assert n == 1 and [r["side"] for r in keep] == [1, -1]


def test_weights_cap_live_share_and_fit_weighted_runs():
    import statarb_ml as R
    live = pd.DataFrame({"source": ["live"] * 10 + ["A"] * 5})
    w = R.live_weights(live, 1000)
    assert abs(w.sum() - 30 - 7.5) < 1e-9                       # under the cap: untouched (10*3 + 5*1.5)
    big = pd.DataFrame({"source": ["live"] * 1000})
    w = R.live_weights(big, 1000)
    assert abs(w.sum() / (w.sum() + 1000) - R.LIVE_SHARE_CAP) < 1e-9
    X = np.random.default_rng(0).normal(size=(200, 4)); y = (X[:, 0] > 0).astype(int)
    for make in R.models().values():
        m = R.fit_weighted(make(), X, y, np.linspace(1, 3, 200))
        assert m.predict_proba(X).shape == (200, 2)


def test_live_forward_never_scores_a_model_that_saw_the_trade():
    import statarb_ml as R
    rng = np.random.default_rng(1)
    base = datetime(2026, 1, 5, tzinfo=timezone.utc)
    rows = []
    for i in range(400):                                            # research rows, one per day-ish
        z = rng.normal()
        t0 = base + timedelta(hours=i * 6)
        rows.append(dict(z=z, abs_z=abs(z), y=int(z + rng.normal(scale=0.5) > 0), pnl=1.0, ts=str(t0), exit_ts=str(t0 + timedelta(hours=5)),
                         pair="MU/QQQ", side=1, **{k: 0.0 for k in R.ML.FEATURES if k not in ("z", "abs_z", "side")}))
    df = pd.DataFrame(rows)
    t1 = base + timedelta(days=200)
    live = []
    for i in range(40):
        z = rng.normal(); t0 = t1 + timedelta(days=i)
        live.append(dict(z=z, abs_z=abs(z), y=int(z + rng.normal(scale=0.5) > 0), pnl=2.0 if z > 0 else -2.0, entry_ts=t0.isoformat(),
                         exit_ts=(t0 + timedelta(hours=5)).isoformat(), source="live", pair="MU/QQQ", side=1,
                         **{k: 0.0 for k in R.ML.FEATURES if k not in ("z", "abs_z", "side")}))
    out = R.live_forward(df, pd.DataFrame(live), R.models()["logit"])
    assert out["n"] >= 30 and out["guard_checked"] and out["auc"] > 0.7           # real signal is recovered forward in time
    assert out["n_live_trades"] == 40 and out["embargo_days"] == R.FWD_EMBARGO_DAYS
    tiny = R.live_forward(df, pd.DataFrame(live[:3]), R.models()["logit"])
    assert tiny["guard_checked"] is False and tiny["auc"] is None
