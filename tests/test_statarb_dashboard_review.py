"""Dashboard helpers added in the institutional review: slippage vs mid, attribution costs."""
from __future__ import annotations

import json
import sqlite3

import pytest

from spreadgrid.dashboard.statarb_api import attribution, mid_slip_bps


def test_mid_slip_bps_adverse_vs_mid():
    # 3 bp model buy: px = mid * 1.0003
    mid = 100.0
    assert mid_slip_bps(100.03, mid, 1.0) == pytest.approx(3.0, abs=1e-6)
    # sell below mid is also adverse (+)
    assert mid_slip_bps(99.97, mid, -1.0) == pytest.approx(3.0, abs=1e-6)
    # buy below mid is negative (favorable)
    assert mid_slip_bps(99.97, mid, 2.0) == pytest.approx(-3.0, abs=1e-6)
    assert mid_slip_bps(None, mid, 1) is None
    assert mid_slip_bps(100, 0, 1) is None


def test_attribution_includes_fees_funding_legs(tmp_path):
    db = tmp_path / "t.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE trades (id INTEGER PRIMARY KEY, ts TEXT, data TEXT)")
    close = dict(type="close", pair="BE/QQQ", pnl=-23.97, fees=0.78, funding=-0.08,
                 leg_a=-27.6, leg_b=4.49)
    c.execute("INSERT INTO trades(ts, data) VALUES('2026-12-01', ?)", (json.dumps(close),))
    c.commit()
    out = attribution(c, {"BE/QQQ": 0.0, "STX/QQQ": 1.5}, {"STX/QQQ": -0.06})
    c.close()
    by = {r["pair"]: r for r in out["by_pair"]}
    assert by["BE/QQQ"]["fees"] == pytest.approx(0.78)
    assert by["BE/QQQ"]["funding"] == pytest.approx(-0.08)
    assert by["BE/QQQ"]["leg_a"] == pytest.approx(-27.6)
    assert by["BE/QQQ"]["trades"] == 1 and by["BE/QQQ"]["wins"] == 0
    assert by["STX/QQQ"]["upnl"] == pytest.approx(1.5) and by["STX/QQQ"]["trades"] == 0
    costs = out["costs"]
    assert costs["fees"] == pytest.approx(0.78)
    assert costs["funding_closed"] == pytest.approx(-0.08)
    assert costs["funding_open"] == pytest.approx(-0.06)
    assert costs["funding"] == pytest.approx(-0.14)
    assert costs["unrealized"] == pytest.approx(1.5)
    assert costs["realized"] == pytest.approx(-23.97)
