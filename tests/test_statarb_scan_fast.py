"""Scanner speed-ups are exact; live z / alerts; wider universe; versioned /api/statarb blocks; bar gap fill."""
import json
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from spreadgrid import statarb as ST
from spreadgrid import statarb_live as L
from spreadgrid import statarb_scan as SC

from test_statarb_live import eng, rules  # noqa: F401  (fixture)


def _pair(rng, n=900, k=0.05):
    y = np.cumsum(rng.normal(0, 0.01, n))
    e = np.zeros(n)
    for i in range(1, n):
        e[i] = (1 - k) * e[i - 1] + rng.normal(0, 0.004)
    return y * 1.3 + e + 0.2, y


def test_adf_fast_matches_reference():
    rng = np.random.default_rng(7)
    for k in (0.002, 0.02, 0.08, 0.3):
        for _ in range(10):
            x, y = _pair(rng, k=k)
            X = np.column_stack([np.ones(len(y)), y])
            (a, b), *_ = np.linalg.lstsq(X, x, rcond=None)
            e = x - a - b * y
            assert SC.adf_stat_fast(e) == pytest.approx(ST.adf_stat(e)[0], abs=1e-8)


def test_test_pair_prefilter_never_changes_decisions():
    rng = np.random.default_rng(3)
    for k in (0.0005, 0.003, 0.05, 0.2):
        for _ in range(8):
            x, y = _pair(rng, k=k)
            new = SC.test_pair(x, y)
            eg = ST.engle_granger(x, y)
            p_ref = ST.mackinnon_p(eg["stat"], 2)
            ref = dict(p=p_ref, hl=ST.half_life(eg["resid"]), hurst=ST.hurst(eg["resid"], 100))
            assert SC.qualifies(new) == SC.qualifies(ref)
            assert SC.degraded(new, 0.9) == SC.degraded(ref, 0.9)
            if not new.get("pre"):
                assert new["p"] == pytest.approx(p_ref, abs=1e-9)
            assert new["beta"] == pytest.approx(eg["beta"]) and {"alpha", "sd"} <= set(new)


def test_live_z_vectorized():
    c = [dict(a="X", b="Y", alpha=0.1, beta=2.0, sd=0.05), dict(a="X", b="Z", alpha=0, beta=1, sd=0.1)]
    z = SC.live_z(c, {"X": math.e ** 2.2, "Y": math.e})
    assert z[0] == pytest.approx((2.2 - 0.1 - 2.0) / 0.05) and z[1] is None


def test_live_scan_alerts_cross_levels_with_hysteresis():
    ns = SimpleNamespace(scan={"ranked": [dict(key="X/Y", a="X", b="Y", qualified=True, alpha=0.0, beta=1.0, sd=0.1,
                                               z=0.0, status="candidate", p=0.01, hl=20)]},
                         mids={"Y": 1.0}, alerts=[], _alert_lvl={}, cand_live=[])
    run = lambda z: (ns.mids.__setitem__("X", math.exp(0.1 * z)), L.StatArbEngine.live_scan(ns))  # noqa: E731
    run(0.5)
    assert ns.alerts == [] and ns.cand_live[0]["z"] == pytest.approx(0.5)
    run(1.6)
    assert [a["level"] for a in ns.alerts] == [1.5] and ns.alerts[0]["side"] == "short spread"
    run(1.7)
    assert len(ns.alerts) == 1                   # no repeat while it stays beyond the level
    run(-2.2)
    assert ns.alerts[-1]["level"] == 2.0 and ns.alerts[-1]["side"] == "long spread"
    run(1.0)
    run(1.6)                                     # back below 1.75 re-arms 1.5
    assert len(ns.alerts) == 3 and ns.alerts[-1]["level"] == 1.5


def test_universe_includes_io_and_etfs(tmp_path, monkeypatch):
    monkeypatch.setattr(L.ML.MetaModel, "load", staticmethod(lambda *a, **k: None))
    r = rules()
    r["scanner"].update(enabled=True, include_etfs=True)
    e = L.StatArbEngine(str(tmp_path / "u.db"), rules=r, factors={}, fetch_mids_fn=lambda: {},
                        fetch_candles_fn=lambda *a: {}, seed_csv=tmp_path / "none.csv")
    um = json.load(open(Path(__file__).resolve().parents[1] / "config/perp_universe.json"))["map"]
    io = [t for t, c in um.items() if c.startswith("io:") and t not in SC.EXCLUDE]
    assert all(t in e.coins for t in io) and "SMH" in e.coins and "TLT" in e.coins
    assert "SNXX" not in e.coins and e.scan_rules["max_active"] == 30 and e.scan_rules["max_per_ticker"] == 3
    assert set(e.universe_by_dex()) >= {"xyz", "para"}


def test_fill_gaps_only_writes_missing(tmp_path):
    bs = L.BarStore(["A", "N"])
    now = datetime(2026, 12, 1, 21, 0, tzinfo=timezone.utc)
    closes = L.closes_on(now.date())
    for c in closes:
        bs.add(L.label_of(c).astimezone(timezone.utc).isoformat(), {"A": 10.0})
    cand = {int((c - timedelta(minutes=30)).timestamp() * 1000): 5.0 + i for i, c in enumerate(closes)}
    n = bs.fill_gaps({"A": "x:A", "N": "x:N"}, {}, fetch=lambda coin, s, e: cand if coin == "x:N" else {}, now=now)
    assert n == len(closes) and bs.px["N"] == [5.0 + i for i in range(len(closes))] and bs.px["A"] == [10.0] * len(closes)


def test_api_versioned_blocks(eng, tmp_path):  # noqa: F811
    from spreadgrid.dashboard import statarb_api as A
    A.DB = tmp_path / "sa.db"
    eng.execute(next(iter(eng.books.values())), "open_long", "z", -2.5)
    eng.j.kv("sa_live", eng.snapshot())
    k = next(iter(eng.books))
    full = A.snapshot(k, None)
    assert {"equity", "events", "books", "veq"} <= set(full) and full["books"]["live"]["exposure"]["gross"] > 0
    assert full["books"]["live"]["nav"] == pytest.approx(A.CAPITAL + full["live"]["totals"]["equity"])
    assert all("live" not in p for p in full["live"]["pairs"] if p["key"] != k)
    lite = A.snapshot(k, None, have=full["v"])
    assert "events" not in lite and "equity" not in lite and "live" in lite and lite["v"] == full["v"]
    eng.execute(list(eng.books.values())[1], "open_short", "z", 2.5)
    A._CACHE.pop("snap", None)
    again = A.snapshot(k, None, have=full["v"])
    assert "events" in again                     # new journal rows -> block resent


def test_closes30_regular_and_early():
    from datetime import date
    from spreadgrid.statarb_live import closes30_on, label30
    cs = closes30_on(date(2026, 12, 1))
    assert [c.strftime("%H:%M") for c in cs] == [
        "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00",
        "13:30", "14:00", "14:30", "15:00", "15:30", "16:00"]
    assert label30(cs[0]).strftime("%H:%M") == "09:30" and label30(cs[-1]).strftime("%H:%M") == "15:30"
    early = closes30_on(date(2026, 11, 27))
    assert early[-1].strftime("%H:%M") == "13:00" and early[0].strftime("%H:%M") == "10:00"
    assert closes30_on(date(2026, 12, 25)) == []


def test_midfreq_shadow_opens_on_30m_z(eng, tmp_path, monkeypatch):
    """Book C decides on 30m z and does not change the live book. Fetches are stubbed (no REST)."""
    import spreadgrid.statarb_shadow as SH
    from datetime import datetime, timedelta, timezone
    from spreadgrid.statarb_live import NY, label30
    cfg = dict(id="C", label="C", bar_minutes=30, L=20, beta_w=30, bond_bars=30, z_stop=5.0, tk=6.0)
    # short windows so a small synthetic store is enough
    sb = SH.MidFreqShadow(eng, cfg, str(tmp_path / "statarb_shadow_C.db"))
    sb._fetch_30m = lambda days=100: None          # no network
    # 80 synthetic 30m bars, last z will be forced
    t0 = datetime(2026, 11, 30, 9, 30, tzinfo=NY)
    for i in range(80):
        ts = (t0 + timedelta(minutes=30 * i)).astimezone(timezone.utc).isoformat()
        # MU drifts up vs QQQ so a short-spread z builds
        px = {"MU": 100 + i * 2.0, "QQQ": 500 + i * 0.2, "TLT": 90.0, "AMD": 200.0, "SNDK": 80.0}
        for b in eng.books:
            a, b_ = b.split("/")
            px.setdefault(a, 100.0)
            px.setdefault(b_, 500.0)
        sb.bars.add(ts, px)
    sb.bar_count = len(sb.bars.labels)
    # force a finite signal path: monkeypatch _signal to a clear short-spread
    sb._signal = lambda a, b: (1.0, 2.5)
    sb._bond_ok = lambda: True
    live_sides = {k: eng.books[k].side for k in eng.books}
    sb._decide()
    opened = [b for b in sb.pos.values() if b.side]
    assert opened, "C should open at least one pair on z=2.5"
    assert opened[0].side == -1 and opened[0].p["z_stop"] == 5.0
    assert all(eng.books[k].side == live_sides[k] for k in eng.books), "live book must be unchanged"
    # attach factory
    out = SH.attach(eng, str(tmp_path / "sa.db"), None, [cfg])
    assert len(out) == 1 and isinstance(out[0], SH.MidFreqShadow)
