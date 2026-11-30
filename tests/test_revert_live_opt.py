"""Optimized live revert settings (user t50s2) and per-leg quantities (user t51u). Paper only."""
import math
from datetime import datetime, timezone

import pytest

from spreadgrid import grid_config as gc
from spreadgrid.bars60 import Bars60, in_session
from spreadgrid.grid_live import GridLive
from spreadgrid.revert_grid import RevertBook


class _NoCost:
    fee_bps = slippage_bps = 0.0
    funding_long_annual = funding_short_annual = 0.0


def _ms(s):
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp() * 1000)


def test_session_hours_new_york():
    assert in_session(_ms("2026-11-30T14:00:00"))          # Mon 09:00 NY
    assert in_session(_ms("2026-11-30T20:00:00"))          # Mon 15:00 NY
    assert not in_session(_ms("2026-11-30T21:00:00"))      # 16:00 NY
    assert not in_session(_ms("2026-11-29T15:00:00"))      # Sunday


def test_bars60_live_buckets_filters_and_backfill():
    h = Bars60()
    t0 = _ms("2026-11-23T14:00:00")
    for i in range(60):                                   # 60 session hours over several days
        day, hr = divmod(i, 7)
        b = t0 + day * 86_400_000 + hr * 3_600_000
        q = 600 * (1 + 0.01 * math.sin(i)); tl = 90 * (1 - 0.01 * math.sin(i))
        h.on_price(b + 60_000, q=q, b=tl)
    h.on_price(t0 + 30 * 86_400_000)                      # roll the last bucket
    f = h.filters()
    assert f["bars"] >= 40 and f["bond_ok"] is True and f["corr70"] < -0.9 and f["trend"] is not None
    # back-fill appends only completed session bars after the last one
    last = h.bars[-1][0]
    fake = {last + k * 3_600_000: 600.0 + k for k in range(1, 200)}
    n0 = h.n
    add = h.backfill(now_ms=last + 100 * 3_600_000, fetch=lambda coin, a, b: fake if "XYZ100" in coin else {k: 90.0 for k in fake})
    assert add > 0 and h.n == n0 + add and all(in_session(b[0]) for b in h.bars)
    assert h.backfill(now_ms=last + 100 * 3_600_000, fetch=lambda *a: {}) == 0   # nothing new
    st = h.state(); h2 = Bars60(); h2.restore(st)
    assert h2.n == h.n and h2.filters()["bars"] == h.filters()["bars"]


def _book(**kw):
    return RevertBook("MU", "rule_60m", 0.01, 8, costs=_NoCost(), target=4.0, entries=1, **kw)


def test_per_leg_quantities_drive_pnl_and_stay_with_open_pairs():
    b = _book(qty_ticker=2, qty_qqq=3)
    b.on_bar(100, 600, math.nan, math.nan, 0, "t0")       # spacing d = 6
    ev = b.on_bar(100, 593, 100, 600, 0, "t1")            # buy-low: long 2 MU / short 3 QQQ
    s = next(iter(b.pos.values()))
    assert ev and s["st"] == 2 and s["sq"] == -3
    b.configure({"qty_ticker": 5.0, "qty_qqq": 1.0})      # new entries only
    ev = b.on_bar(101, 593, 100, 593, 0, "t2")            # gross 2*1 + -3*0 = 2 < 4: open
    assert not [e for e in ev if "pnl" in e]
    assert s["st"] == 2 and s["sq"] == -3
    ev = b.on_bar(101, 592, 101, 593, 0, "t3")            # gross 2*1 + -3*(-1) = 5 >= 4: target
    c = [e for e in ev if "pnl" in e]
    assert c and c[0]["pnl"] == pytest.approx(5.0) and c[0]["qty_ticker"] == 2 and c[0]["qty_qqq"] == 3


def test_bond_and_trend_filters_gate_entries_and_time_stop_closes():
    b = _book(bond_filter=True, trend_filter=1.0, time_stop_bars=3)
    b.ctx = {"bond_ok": False, "trend": 0.0, "n": 10}
    b.on_bar(100, 600, math.nan, math.nan, 0, "t0")
    assert not b.on_bar(100, 593, 100, 600, 0, "t1") and b.blocked["buy_low"] and b.blocked["sell_high"]
    b.ctx = {"bond_ok": True, "trend": -0.02, "n": 10}     # QQQ downtrend 2% > 1 x 1% step: no buy-low
    assert not b.on_bar(100, 586, 100, 593, 0, "t2") and b.blocked["buy_low"] and not b.blocked["sell_high"]
    b.ctx = {"bond_ok": True, "trend": 0.0, "n": 10}
    ev = b.on_bar(100, 579, 100, 586, 0, "t3")
    assert ev and len(b.pos) == 1
    b.ctx = {"bond_ok": True, "trend": 0.0, "n": 12}
    assert not [e for e in b.on_bar(99, 579, 100, 579, 0, "t4") if "pnl" in e]
    b.ctx = {"bond_ok": True, "trend": 0.0, "n": 13}       # 3 completed 60m bars held: time stop
    c = [e for e in b.on_bar(99, 579, 99, 579, 0, "t5") if "pnl" in e]
    assert c and c[0]["reason"] == "time_stop" and not b.pos


def test_config_validates_quantities_and_filters():
    ok, e = gc.validate("MU", "rule_60m", {"qty_ticker": 2, "qty_qqq": 1, "bond_filter": True, "trend_filter": 1.0,
                                           "time_stop_bars": 140})
    assert not e and ok["qty_ticker"] == 2
    for bad in ({"qty_ticker": 0}, {"qty_qqq": 101}, {"bond_filter": "yes"}, {"trend_filter": -1}, {"time_stop_bars": 1.5}):
        assert gc.validate("MU", "rule_60m", bad)[1]


def test_epoch_bump_archives_revert_books_and_starts_fresh(tmp_path, monkeypatch):
    p = tmp_path / "grid_pairs.json"
    monkeypatch.setattr(gc, "PATH", p)
    cfg = gc.fresh()
    for ps in ("rule_60m", "rule_fast"):
        cfg["pairs"]["MU"][ps].update(mode="revert", zone="follow", kind="qqq")
    gc.save(cfg, p)
    db = str(tmp_path / "j.db")
    g = GridLive(db, ["MU"], {"QQQ": 1.0})
    g.books[0].realized = 12.5; g.books[0].n_closed = 3
    g.j.kv("grid_state", {"asof": "x", "count": 0, "books": {b.key: b.state() for b in g.books}, "epoch": 1})
    g.j.kv("grid_live", g.snapshot()); g.j.db.commit(); g.j.db.close()
    cfg = gc.load(p); cfg["epoch"] = 2; gc.save(cfg, p)
    g2 = GridLive(db, ["MU"], {"QQQ": 1.0})
    assert g2.epoch == 2 and all(b.realized == 0 and b.n_closed == 0 for b in g2.books)
    a = g2.archived_summary()
    assert a["books"] == 2 and a["realized"] == pytest.approx(12.5)
    g2.j.db.close()
    g3 = GridLive(db, ["MU"], {"QQQ": 1.0})               # same epoch again: nothing more archived
    assert g3.archived_summary()["n_archives"] == 1
