"""Stat-arb v2 PAPER engine: calendar, broker, OMS/risk, reconciliation, restart, scanner, ML gate, API."""
import json
import math
import time
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from spreadgrid import statarb_live as L
from spreadgrid import statarb_scan as SC

RULES = json.load(open(Path(__file__).resolve().parents[1] / "config/statarb_rules.json"))


def rules(**risk):
    r = json.loads(json.dumps(RULES))
    r["scanner"]["enabled"] = False
    r["pairs"] = r["pairs"][:3]
    r.pop("extra_pairs", None)          # extra pairs (book G) have their own test
    r["risk"].update(risk)
    return r


@pytest.fixture
def eng(tmp_path, monkeypatch):
    monkeypatch.setattr(L.ML.MetaModel, "load", staticmethod(lambda *a, **k: None))
    e = L.StatArbEngine(str(tmp_path / "sa.db"), rules=rules(), factors={}, fetch_mids_fn=lambda: {},
                        fetch_candles_fn=lambda *a: {}, seed_csv=tmp_path / "none.csv")
    for b in e.books.values():
        e.mids[b.a], e.mids[b.b] = 100.0, 500.0
        b.last_beta, b.last_z = 1.0, -2.5
    e.mid_ts = time.time()
    return e


# ---------------------------------------------------------------- calendar
def test_calendar_closes_and_labels():
    cs = L.closes_on(date(2026, 12, 1))
    assert [c.strftime("%H:%M") for c in cs] == ["10:30", "11:30", "12:30", "13:30", "14:30", "15:30", "16:00"]
    assert L.label_of(cs[0]).strftime("%H:%M") == "09:30" and L.label_of(cs[-1]).strftime("%H:%M") == "15:30"
    early = L.closes_on(date(2026, 11, 27))
    assert early[-1].strftime("%H:%M") == "13:00" and len(early) == 4
    assert L.closes_on(date(2026, 12, 25)) == [] and L.closes_on(date(2026, 12, 5)) == []
    sat = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    assert L.last_close(sat).date() == date(2026, 12, 4) and L.next_close(sat).date() == date(2026, 12, 7)
    assert not L.in_session(sat)


# ---------------------------------------------------------------- broker
def test_paper_broker_adverse_fill_and_fee():
    o = L.Order(1, "t", "X/QQQ", "open_long", "z", [dict(sym="X", coin="x", qty=2.0), dict(sym="QQQ", coin="q", qty=-1.0)])
    f = L.PaperBroker(4.5, 3.0).submit(o, {"X": 100.0, "QQQ": 500.0})
    assert f[0].px == pytest.approx(100.03) and f[1].px == pytest.approx(499.85)
    assert f[0].fee == pytest.approx(2 * 100.03 * 4.5e-4)
    with pytest.raises(L.BrokerReject):
        L.PaperBroker().submit(o, {"X": 100.0})


def test_live_broker_refused(tmp_path):
    with pytest.raises(L.BrokerReject):
        L.HyperliquidBroker().submit(L.Order(1, "t", "p", "close", "r", []), {})
    with pytest.raises(SystemExit):
        L.StatArbEngine(str(tmp_path / "x.db"), rules=rules(), broker=L.HyperliquidBroker(), factors={})
    r = rules(); r["enabled_live"] = True
    with pytest.raises(SystemExit):
        L.StatArbEngine(str(tmp_path / "y.db"), rules=r, factors={})


# ---------------------------------------------------------------- OMS + risk
def test_open_close_lifecycle_and_journal(eng):
    b = next(iter(eng.books.values()))
    assert eng.execute(b, "open_long", "z entry", -2.5)
    assert b.side == 1 and b.qa > 0 and b.qb < 0
    states = [json.loads(d)["state"] for (d,) in eng.j.db.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"order\"%'")]
    assert states == ["NEW", "SUBMITTED", "FILLED"]
    eng.mids[b.a] *= 1.01
    assert eng.execute(b, "close", "target (z back)", 0.0)
    assert b.side == 0 and b.trades == 1
    close = [json.loads(d) for (d,) in eng.j.db.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"close\"%'")][0]
    assert close["pnl"] == pytest.approx(b.realized, abs=1e-4)
    assert eng.reconcile()["ok"]


def test_risk_rejects(eng):
    bs = list(eng.books.values())
    eng.risk.cfg["max_open"] = 1
    assert eng.execute(bs[0], "open_long", "z", -2.5)
    assert not eng.execute(bs[1], "open_long", "z", -2.5) and "max open" in bs[1].block
    eng.risk.cfg["max_open"] = 8
    eng.risk.kill, eng.risk.kill_reason = True, "test"
    assert not eng.execute(bs[1], "open_long", "z", -2.5) and "kill" in bs[1].block
    assert eng.execute(bs[0], "close", "kill", 0.0)          # closes are never blocked by the kill switch
    eng.risk.kill = False
    eng.mid_ts = time.time() - 10_000
    assert not eng.execute(bs[1], "open_long", "z", -2.5) and "stale" in bs[1].block
    eng.mid_ts = time.time()
    eng.bar_px = {bs[1].a: 90.0}
    assert not eng.execute(bs[1], "open_long", "z", -2.5) and "since the bar close" in bs[1].block
    eng.bar_px = {}
    eng.risk.cfg["max_gross"] = 10
    assert not eng.execute(bs[1], "open_long", "z", -2.5) and "max gross" in bs[1].block


def test_reconciliation_mismatch_kills_without_flatten(eng):
    b = next(iter(eng.books.values()))
    eng.execute(b, "open_long", "z", -2.5)
    b.qa += 1.0                                              # book drifts from the fill log
    r = eng.reconcile()
    assert not r["ok"] and eng.risk.kill and eng.risk.kill_reason == "reconciliation mismatch"
    eng.tick()
    assert b.side == 1                                       # left for a human: not auto-flattened


def test_usd_stop_and_manual_commands(eng):
    b = next(iter(eng.books.values()))
    eng.execute(b, "open_long", "z", -2.5)
    eng.mids[b.b] = 800.0                                   # short QQQ leg loses > $150
    eng.tick()
    assert b.side == 0 and b.cool
    from spreadgrid.dashboard import statarb_api as A
    A.DB = Path(eng.j.db.execute("PRAGMA database_list").fetchone()[2])
    A.command({"kill": True}, "test")
    eng.tick()
    assert eng.risk.kill and eng.risk.kill_reason.startswith("manual")
    A.command({"kill": False}, "test")
    eng.tick()
    assert not eng.risk.kill
    with pytest.raises(ValueError):
        A.command({}, "test")


def test_restart_restores_positions_and_ignores_old_commands(eng, tmp_path, monkeypatch):
    b = next(iter(eng.books.values()))
    eng.execute(b, "open_short", "z", 2.5)
    from spreadgrid.dashboard import statarb_api as A
    A.DB = tmp_path / "sa.db"
    A.command({"flatten": True}, "old")
    eng.save()
    e2 = L.StatArbEngine(str(tmp_path / "sa.db"), rules=rules(), factors={}, fetch_mids_fn=lambda: {},
                         fetch_candles_fn=lambda *a: {}, seed_csv=tmp_path / "none.csv")
    assert e2.restore()
    b2 = e2.books[b.key]
    assert b2.side == -1 and b2.qa == pytest.approx(b.qa) and e2.oid == eng.oid
    assert e2.reconcile()["ok"]
    c = e2.j.kv("sa_cmd"); e2._cmd_seq = c["seq"]              # what start() does
    for bb in e2.books.values():
        e2.mids[bb.a], e2.mids[bb.b] = 100.0, 500.0
    e2.mid_ts = time.time()
    e2.tick()
    assert b2.side == -1                                     # stale flatten command not replayed


def test_on_bar_respects_retired_and_bond_filter(eng, monkeypatch):
    bs = list(eng.books.values())
    sig = {bs[0].key: -2.5, bs[1].key: -2.6, bs[2].key: 0.1}
    monkeypatch.setattr(eng, "compute", lambda b: (1.0, sig[b.key], 0.0, np.zeros(5), np.zeros(5), np.ones(5)))
    monkeypatch.setattr(eng, "_hl", lambda *a: 10.0)
    monkeypatch.setattr(eng, "bond_ok", lambda: (True, -0.3))
    monkeypatch.setattr(eng, "publish_history", lambda *a: None)
    bs[1].status = "retired"
    eng.on_bar(L.closes_on(date(2026, 12, 1))[0])
    assert bs[0].side == 1 and bs[1].side == 0 and "retired" in bs[1].block and bs[2].side == 0
    # retirement never force-closes: retire the open pair, then a neutral-ish bar keeps it open
    bs[0].status = "retired"; sig[bs[0].key] = -1.5
    eng.on_bar(L.closes_on(date(2026, 12, 1))[1])
    assert bs[0].side == 1
    monkeypatch.setattr(eng, "bond_ok", lambda: (False, 0.2))
    sig[bs[2].key] = 2.4
    eng.on_bar(L.closes_on(date(2026, 12, 1))[2])
    assert bs[2].side == 0 and "bond filter" in bs[2].block


# ---------------------------------------------------------------- scanner
def _coint_universe(n=900, seed=1):
    rng = np.random.default_rng(seed)
    q = np.cumsum(rng.normal(0, 0.01, n))
    out = {"QQQ": q}
    for i in range(6):
        e = np.zeros(n)
        for t in range(1, n):
            e[t] = 0.95 * e[t - 1] + rng.normal(0, 0.004)
        out[f"S{i}"] = 1.2 * q + e
    out["RW"] = np.cumsum(rng.normal(0, 0.01, n)) + 0.3 * q
    return out


def test_scanner_caps_and_retire():
    lp = _coint_universe()
    sc = SC.scan(lp)
    assert any(v["qualified"] for v in sc.values())
    r = dict(SC.RULES, max_active=4, max_per_ticker=1, max_qqq=2)
    act, added, retired = SC.update_active({}, sc, lp, set(), r)
    assert 0 < len(act) <= 4 and not retired
    assert sum(1 for v in act.values() if v["b"] == "QQQ") <= 2
    for s in {v["a"] for v in act.values()} | {v["b"] for v in act.values()} - {"QQQ"}:
        assert sum(1 for v in act.values() if s in (v["a"], v["b"])) <= 1
    k = next(iter(act))
    bad = {kk: dict(v) for kk, v in sc.items()}
    bad[k].update(p=0.5, qualified=False)
    act2, _, ret2 = SC.update_active(dict(act), bad, lp, set(), r)
    assert k not in act2 and any(x["key"] == k for x in ret2)
    core = {"S0/QQQ"}
    act3, _, ret3 = SC.update_active({"S0/QQQ": dict(a="S0", b="QQQ", core=True)}, {}, lp, core, r)
    assert "S0/QQQ" in act3 and not ret3                      # core pairs are never retired


# ---------------------------------------------------------------- ML gate
class _M:
    def __init__(self, mode, p):
        self.mode, self.p, self.meta = mode, p, {"threshold": 0.8, "version": "vT"}

    def prob(self, f):
        return self.p

    def allow(self, p):
        return p >= 0.8


def test_ml_shadow_never_blocks_live_vetoes(eng, monkeypatch):
    b = next(iter(eng.books.values()))
    monkeypatch.setattr(L.ML, "features_at", lambda *a, **k: {"z": -2.5})
    monkeypatch.setattr(L.S, "zscore", lambda *a, **k: np.zeros(10))
    monkeypatch.setitem(L.S.BETA_FN, b.p["beta"], lambda x, y, w: np.ones(len(x)))
    eng.bars.labels = ["2026-12-01T14:30:00+00:00"]
    monkeypatch.setattr(eng.bars, "arr", lambda s: np.full(10, 100.0))
    monkeypatch.setattr(eng, "_model_mtime", lambda: eng.model_mtime)
    eng.model = _M("shadow", 0.1)
    ok, p, _ = eng.ml_check(b, 1)
    assert ok and p == 0.1 and "shadow" in b.ml_note
    eng.model = _M("live", 0.1)
    ok, _, _ = eng.ml_check(b, 1)
    assert not ok and b.ml_note == "veto"
    eng.model = _M("live", 0.9)
    assert eng.ml_check(b, 1)[0]


def test_ml_features_finite():
    from spreadgrid import statarb_ml as ML
    rng = np.random.default_rng(0)
    n = 600
    q = 100 * np.exp(np.cumsum(rng.normal(0, 0.003, n)))
    a = q * np.exp(rng.normal(0, 0.01, n)); t = 90 * np.exp(np.cumsum(rng.normal(0, 0.002, n)))
    x, y = np.log(a), np.log(q)
    beta = np.ones(n); z = (x - y - (x - y).mean()) / (x - y).std()
    f = ML.features_at(n - 1, a, q, q, t, beta, z, 1, 14, 2, True, 0.065, 0.03)
    assert set(ML.FEATURES) <= set(f)
    X = ML.matrix([f])
    assert X.shape == (1, len(ML.FEATURES))


# ---------------------------------------------------------------- API
def test_api_snapshot_and_backtest(eng, tmp_path):
    from spreadgrid.dashboard import statarb_api as A
    A.DB = tmp_path / "sa.db"
    eng.execute(next(iter(eng.books.values())), "open_long", "z", -2.5)
    eng.j.kv("sa_live", eng.snapshot())
    s = A.snapshot(next(iter(eng.books)), None)
    assert s["live"]["paper_only"] and len(s["live"]["pairs"]) == 3 and s["events"][0]["eid"] and any(e["type"] == "fill" for e in s["events"])
    bt = A.backtest()
    assert "final" in bt and "ml" in bt and "scan" in bt
    A.DB = tmp_path / "missing.db"
    assert "error" in A.snapshot(None, None)


def test_on_bar_real_signal_path(eng):
    """No mocks on compute/_hl/bond_ok/publish_history: a full bar on synthetic bars must run end to end."""
    from datetime import timedelta
    rng = np.random.default_rng(3)
    n = 620
    q = 500 * np.exp(np.cumsum(rng.normal(0, 0.004, n)))
    t = 90 * np.exp(np.cumsum(rng.normal(0, 0.002, n)))
    t0 = datetime(2026, 6, 1, 13, 30, tzinfo=timezone.utc)
    syms = {b.a for b in eng.books.values()}
    paths = {s: 100 * np.exp(1.5 * np.log(q / q[0]) + np.cumsum(rng.normal(0, 0.003, n)) * 0.3) for s in syms}
    for i in range(n):
        px = {"QQQ": q[i], "TLT": t[i], **{s: paths[s][i] for s in syms}}
        eng.bars.add((t0 + timedelta(hours=i)).isoformat(), px)
    eng.mids.update({"QQQ": q[-1], "TLT": t[-1], **{s: paths[s][-1] for s in syms}})
    eng.on_bar(L.closes_on(date(2026, 12, 1))[0])
    assert eng.bar_count == 1
    for b in eng.books.values():
        assert math.isfinite(b.last_z) and math.isfinite(b.last_beta) and math.isfinite(b.hl)
    assert eng.j.kv("sa_hist")["pairs"] and eng.reconcile()["ok"]


def _scanner_book(eng, a="X"):
    """Add a non-core scanner pair to a fixture engine (core set is already frozen)."""
    eng.coins[a] = f"xyz:{a}"
    b = eng._new_book(a, "QQQ", status="active")
    eng.books[b.key] = b
    eng.mids[a] = 100.0
    b.last_beta, b.last_z = 1.0, -2.5
    return b


def test_live_core_only_blocks_new_scanner_entries_but_manages_open(eng, monkeypatch):
    """live_entries=core: no new Live entries on scanner pairs; an already-open one is not force-closed."""
    from tests.test_statarb_shadow import _bar
    eng.live_entries = "core"
    core = next(iter(eng.books.values()))
    sc = _scanner_book(eng)
    assert sc.key not in eng.core
    sig = {b.key: -2.5 for b in eng.books.values()}
    _bar(eng, monkeypatch, sig, 0)
    assert core.side == 1 and sc.side == 0 and "core-17" in sc.block
    snap = eng.snapshot()
    assert snap["scanner"]["live_entries"] == "core"

    # already-open scanner position is kept through a non-exit bar (z still past z_in, not back to z_out)
    eng.live_entries = "all"
    sc.block = ""
    _bar(eng, monkeypatch, sig, 1)
    assert sc.side == 1                                  # flag off: scanner may enter
    eng.live_entries = "core"
    sig[sc.key] = -1.5                                   # still in trade; not a target/stop
    _bar(eng, monkeypatch, sig, 2)
    assert sc.side == 1                                  # not force-closed
    sig[sc.key] = -0.2                                   # normal target exit
    _bar(eng, monkeypatch, sig, 3)
    assert sc.side == 0 and sc.trades == 1


def test_api_live_label_is_core_17_when_flag_is_on(eng, tmp_path):
    from spreadgrid.dashboard import statarb_api as A
    A.DB = tmp_path / "sa.db"
    eng.live_entries = "core"
    eng.j.kv("sa_live", eng.snapshot())
    s = A.snapshot(None, None)
    live = next(v for v in s["variants"] if v["id"] == "live")
    assert live["label"] == "Live · core 17"


def test_manual_earnings_skip_blocks_live_entries_and_survives_restart(eng, tmp_path, monkeypatch):
    """Dashboard skip of a ticker: Live takes no new entries on pairs with it, the others trade; persists."""
    from spreadgrid import earnings_cal as EC
    from spreadgrid.dashboard import statarb_api as API
    from tests.test_statarb_shadow import _bar
    bs = list(eng.books.values())
    t = bs[0].a
    EC.reset()
    cal = EC.get(tmp_path / "ec.json")
    today = EC.ny_today()
    cal.seed({t: [{"date": today.isoformat(), "hour": 17}]}, day=today)
    info = eng.earnings_info()
    assert info[t]["when"] == "after close" and info[t]["in_skip_window"]
    snap = eng.snapshot()
    assert snap["earnings"]["upcoming"][0]["ticker"] == t
    assert next(p for p in snap["pairs"] if p["key"] == bs[0].key)["earn"][0]["ticker"] == t
    monkeypatch.setattr(API, "DB", str(tmp_path / "sa.db"))
    API.command({"skip": t.lower(), "on": True}, by="test")
    eng.tick()
    assert eng.skip == {t}
    _bar(eng, monkeypatch, {b.key: -2.5 for b in bs}, 0)
    assert bs[0].side == 0 and "manual skip" in bs[0].block
    assert any(b.side for b in bs[1:] if t not in (b.a, b.b))
    assert next(p for p in eng.snapshot()["pairs"] if p["key"] == bs[0].key)["skipped"] == [t]
    eng.save()
    e2 = L.StatArbEngine(str(tmp_path / "sa.db"), rules=rules(), factors={}, fetch_mids_fn=lambda: {},
                         fetch_candles_fn=lambda *a: {}, seed_csv=tmp_path / "none.csv")
    assert e2.restore() and e2.skip == {t}
    API.command({"skip": t, "on": False}, by="test")
    e2.tick()
    assert e2.skip == set()
    with pytest.raises(ValueError):
        API.command({"skip": "A;B"}, by="test")
    EC.reset()
