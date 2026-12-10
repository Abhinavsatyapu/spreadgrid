"""PAPER shadow books: same signals as the live book, own overrides, own journal; live book untouched."""
import json
from pathlib import Path
import math
from datetime import date

import numpy as np
import pytest

from spreadgrid import statarb_live as L
from spreadgrid import statarb_shadow as SH
from tests.test_statarb_live import _M, eng  # noqa: F401  (fixture)

A_CFG = {"id": "A", "label": "A", "z_stop": 5.0, "tk": 6.0}
B_CFG = {"id": "B", "label": "B", "ml_min": 0.5, "ml_fallback": "rule"}


def _bar(eng, monkeypatch, sig, i=0, bond=True):
    monkeypatch.setattr(eng, "compute", lambda b: (1.0, sig[b.key], 0.0, np.zeros(5), np.zeros(5), np.ones(5)))
    monkeypatch.setattr(eng, "_hl", lambda *a: 10.0)
    monkeypatch.setattr(eng, "bond_ok", lambda: (bond, -0.3 if bond else 0.2))
    monkeypatch.setattr(eng, "publish_history", lambda *a: None)
    eng.on_bar(L.closes_on(date(2026, 12, 1))[i])


def _live_journal(eng):
    return [r for r in eng.j.db.execute("SELECT id, data FROM trades ORDER BY id")]


def test_shadow_follows_live_signals_with_own_exit_rules(eng, tmp_path, monkeypatch):
    sa, = SH.attach(eng, str(tmp_path / "sa.db"), None, [A_CFG])
    bs = list(eng.books.values())
    sig = {bs[0].key: -2.5, bs[1].key: 0.1, bs[2].key: 0.1}
    _bar(eng, monkeypatch, sig, 0)
    assert bs[0].side == 1 and sa.pos[bs[0].key].side == 1          # both books entered on the same signal
    assert sa.pos[bs[0].key].tmax == int(L.S.tmax_from_hl(np.array([10.0]), 6.0, bs[0].p["L"])[0])
    assert bs[0].tmax == int(L.S.tmax_from_hl(np.array([10.0]), 3.0, bs[0].p["L"])[0])
    sig[bs[0].key] = -4.3                                           # beyond the live z stop 4, inside A's 5
    _bar(eng, monkeypatch, sig, 1)
    assert bs[0].side == 0 and sa.pos[bs[0].key].side == 1
    sig[bs[0].key] = -0.3                                           # back to target: A exits too
    _bar(eng, monkeypatch, sig, 2)
    assert sa.pos[bs[0].key].side == 0 and sa.pos[bs[0].key].trades == 1
    # own journal, own fills; the live journal holds no shadow rows
    assert sa.reconcile()["ok"] and eng.reconcile()["ok"]
    assert all("variant" not in json.loads(d) for _, d in _live_journal(eng))
    closes = [json.loads(d) for (d,) in sa.j.db.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"close\"%'")]
    assert len(closes) == 1 and closes[0]["variant"] == "A"
    sa.tick(); sa.publish()
    st = sa.j.kv("sh_live")["stats"]
    assert st["trades"] == 1 and st["max_dd"] <= 0


def test_shadow_does_not_change_live_book(eng, tmp_path, monkeypatch):
    """Live decisions and journal are identical with and without shadow books."""
    bs = list(eng.books.values())
    sig = {bs[0].key: -2.5, bs[1].key: 2.6, bs[2].key: -4.5}
    import copy
    e2 = copy.copy(eng)
    _bar(eng, monkeypatch, sig, 0)
    live_a = [(b.key, b.side, round(b.qa, 6)) for b in eng.books.values()]
    ev_a = [json.loads(d)["type"] for _, d in _live_journal(eng)]
    # fresh engine with shadows attached
    e3 = L.StatArbEngine(str(tmp_path / "sb.db"), rules=eng.rules, factors={}, fetch_mids_fn=lambda: {},
                         fetch_candles_fn=lambda *a: {}, seed_csv=tmp_path / "none.csv")
    for b in e3.books.values():
        e3.mids[b.a], e3.mids[b.b] = 100.0, 500.0
        b.last_beta = 1.0
    e3.mid_ts = eng.mid_ts
    SH.attach(e3, str(tmp_path / "sb.db"), None, [A_CFG, B_CFG])
    _bar(e3, monkeypatch, sig, 0)
    assert [(b.key, b.side, round(b.qa, 6)) for b in e3.books.values()] == live_a
    assert [json.loads(d)["type"] for _, d in _live_journal(e3)] == ev_a
    assert "hl_now" not in e3.j.kv("sa_state")["books"][bs[0].key]
    assert e2 is not None


def test_ml_gate_take_veto_and_fallback(eng, tmp_path, monkeypatch):
    sb, = SH.attach(eng, str(tmp_path / "sa.db"), None, [B_CFG])
    bs = list(eng.books.values())
    sig = {bs[0].key: -2.5, bs[1].key: 2.6, bs[2].key: 0.1}
    probs = {bs[0].key: 0.7, bs[1].key: 0.3}
    monkeypatch.setattr(sb, "ml_prob", lambda lv, side: (probs[lv.key], "", {"z": 1.0}))
    _bar(eng, monkeypatch, sig, 0)
    assert sb.pos[bs[0].key].side == 1 and sb.pos[bs[1].key].side == 0 and "ML" in sb.pos[bs[1].key].block
    assert bs[1].side == -1                                           # the live book still took it
    ml = [json.loads(d) for (d,) in sb.j.db.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"ml\"%'")]
    assert {m["decision"] for m in ml} == {"take", "veto"}
    # no probability -> explicit rule fallback (logged), or skip when configured
    monkeypatch.setattr(sb, "ml_prob", lambda lv, side: (math.nan, "only 10 bars of history (features need 950)", {}))
    sig[bs[2].key] = 2.7
    _bar(eng, monkeypatch, sig, 1)
    assert sb.pos[bs[2].key].side == -1 and sb.ml_counts["fallback"] == 1
    assert sb.pos[bs[1].key].side == 0 and "episode" in sb.pos[bs[1].key].block     # vetoed episode stays vetoed
    sb.cfg["ml_fallback"] = "skip"
    sb.execute(sb.pos[bs[2].key], bs[2], "close", "test", 0.0)
    sb.pos[bs[2].key].cool = False
    _bar(eng, monkeypatch, sig, 2)
    assert sb.pos[bs[2].key].side == 0 and sb.ml_counts["skip"] == 1


def test_ml_prob_without_model_or_history(eng, tmp_path, monkeypatch):
    sb, = SH.attach(eng, str(tmp_path / "sa.db"), None, [B_CFG])
    b = next(iter(eng.books.values()))
    monkeypatch.setattr(L.ML.MetaModel, "load", staticmethod(lambda *a, **k: None))
    p, why, _ = sb.ml_prob(b, 1)
    assert math.isnan(p) and "no model" in why
    monkeypatch.setattr(L.ML.MetaModel, "load", staticmethod(lambda *a, **k: _M("shadow", 0.9)))
    sb.model = None
    p, why, _ = sb.ml_prob(b, 1)
    assert math.isnan(p) and "history" in why


def test_shadow_usd_stop_daily_kill_and_restore(eng, tmp_path, monkeypatch):
    sa, = SH.attach(eng, str(tmp_path / "sa.db"), None, [A_CFG])
    bs = list(eng.books.values())
    _bar(eng, monkeypatch, {bs[0].key: -2.5, bs[1].key: 0.1, bs[2].key: 0.1}, 0)
    b = sa.pos[bs[0].key]
    assert b.side == 1
    # restart: positions come back from the shadow journal
    s2 = SH.ShadowBook(eng, A_CFG, sa.db_path)
    assert s2.restore() and s2.pos[bs[0].key].side == 1 and s2.reconcile()["ok"]
    eng.mids[b.b] = 500.0 + 200.0 / abs(b.qb)                         # -$200 on the short QQQ leg
    sa.tick()
    assert b.side == 0 and b.cool
    cl = [json.loads(d) for (d,) in sa.j.db.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"close\"%'")]
    assert cl[-1]["reason"] in ("$ stop", "daily loss kill")


def test_api_variants(eng, tmp_path, monkeypatch):
    from spreadgrid.dashboard import statarb_api as A
    A.DB = tmp_path / "sa.db"
    monkeypatch.setattr(SH, "load_cfg", lambda *a: [A_CFG])
    import spreadgrid.statarb_shadow_cfg as C
    monkeypatch.setattr(C, "load_cfg", lambda *a: [A_CFG, B_CFG])
    sa, = SH.attach(eng, str(tmp_path / "sa.db"), None, [A_CFG])
    bs = list(eng.books.values())
    _bar(eng, monkeypatch, {bs[0].key: -2.5, bs[1].key: 0.1, bs[2].key: 0.1}, 0)
    sa.publish()
    eng.j.kv("sa_live", eng.snapshot())
    s = A.snapshot(bs[0].key, None)
    v = {x["id"]: x for x in s["variants"]}
    assert set(v) == {"live", "A", "B"} and v["live"]["open"] == 1 and v["A"]["open"] == 1
    assert s["veq"]["A"] and v["A"]["markers"][0]["variant"] == "A" and "error" in v["B"]


def test_shadow_open_events_record_entry_features_without_changing_decisions(eng, tmp_path, monkeypatch):
    """A (no ML gate) and B (gated) both write the entry-time features on the open event, for the weekly retrain."""
    sa, sb = SH.attach(eng, str(tmp_path / "sa.db"), None, [A_CFG, B_CFG])
    bs = list(eng.books.values())
    sig = {bs[0].key: -2.5, bs[1].key: 0.1, bs[2].key: 0.1}
    feats = {"z": -2.5, "side": 1, "hl": 12.0}
    monkeypatch.setattr(sa, "ml_prob", lambda lv, side: (0.4, "", feats))     # even a "veto-sized" p must not block A
    monkeypatch.setattr(sb, "ml_prob", lambda lv, side: (0.9, "", feats))
    _bar(eng, monkeypatch, sig, 0)
    assert sa.pos[bs[0].key].side == 1 and sb.pos[bs[0].key].side == 1
    for book in (sa, sb):
        op = [json.loads(d) for (d,) in book.j.db.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"open\"%'")]
        assert len(op) == 1 and op[0]["features"] == feats
    # a failing feature computation never stops A from trading
    sig = {bs[0].key: 0.1, bs[1].key: 2.6, bs[2].key: 0.1}
    monkeypatch.setattr(sa, "ml_prob", lambda lv, side: (_ for _ in ()).throw(RuntimeError("boom")))
    _bar(eng, monkeypatch, sig, 1)
    assert sa.pos[bs[1].key].side == -1


D_CFG = {"id": "D", "label": "D", "liq_gate": "strict", "q_max_p": 0.01, "q_max_hl": 60.0, "q_max_hurst": 0.40,
         "q_min_corr": 0.70}


def test_liq_grade_and_pair_liq_use_worse_leg(eng):
    b = next(iter(eng.books.values()))
    good = dict(vlm=5e6, spread_bp=2.0, oi_usd=2e6, depth10=2e4, depth25=8e4, touch_bp=1.0)
    eng.liq[b.coin_a] = dict(good)
    eng.liq[b.coin_b] = dict(good, depth10=1e3)                  # thin B leg near the touch
    L_ = eng.pair_liq(b)
    assert L_["depth10"] == 1e3 and L_["grade"] == "thin"
    eng.liq[b.coin_b] = dict(good)
    assert eng.pair_liq(b)["grade"] == "ok"
    assert L.liq_grade(dict(vlm=1e5, spread_bp=3.0)) == "illiquid" and L.liq_grade({}) == "?"


def test_book_d_gate_blocks_illiquid_or_weak_scanner_pairs_only(eng, tmp_path, monkeypatch):
    sd, = SH.attach(eng, str(tmp_path / "sa.db"), None, [D_CFG])
    core = next(iter(eng.books.values()))
    assert sd.gate_block(core) == ""                              # core pairs are exempt
    a, b = "AAA", "BBB"
    eng.coins.update({a: "xyz:AAA", b: "xyz:BBB"})
    lv = eng._new_book(a, b, "active")
    k = lv.key
    good = dict(vlm=5e6, spread_bp=2.0, oi_usd=2e6, depth10=2e4, depth25=8e4, touch_bp=1.0)
    eng.liq["xyz:AAA"], eng.liq["xyz:BBB"] = dict(good), dict(good, vlm=2e5)
    assert sd.gate_block(lv).startswith("liquidity gate")
    eng.liq["xyz:BBB"] = dict(good)
    eng.scan["active"] = {k: dict(a=a, b=b, p=0.03, hl=20.0, hurst=0.3, corr=0.8)}
    assert sd.gate_block(lv).startswith("quality gate")
    eng.scan["active"][k]["p"] = 0.004
    assert sd.gate_block(lv) == ""


def test_shadow_still_enters_scanner_pairs_when_live_is_core_only(eng, tmp_path, monkeypatch):
    """The Live core-17 gate must not set allow=False; shadows A/B/C/D still trade scanner pairs; book E follows Live and does not."""
    from tests.test_statarb_live import _scanner_book
    eng.live_entries = "core"
    sa, = SH.attach(eng, str(tmp_path / "sa.db"), None, [A_CFG])
    sc = _scanner_book(eng)
    core = next(b for b in eng.books.values() if b.key in eng.core)
    sig = {b.key: 0.1 for b in eng.books.values()}
    sig[core.key] = -2.5
    sig[sc.key] = -2.5
    _bar(eng, monkeypatch, sig, 0)
    assert core.side == 1 and sc.side == 0 and "core-17" in sc.block
    assert sa.pos[core.key].side == 1 and sa.pos[sc.key].side == 1
    assert sc.allow is True                                 # bond/allow left intact for shadows


E_CFG = {"id": "E", "label": "E: Live + earnings skip", "follow_live": True,
         "earnings_skip": {"before": 1, "after": 1}}


def _seed_earn(sb, events, day=date(2026, 12, 1)):
    from spreadgrid import earnings_cal as EC
    EC.reset()
    sb._earn = EC.Calendar(Path(sb.db_path).with_name("earnings_cal.json"))
    sb._earn.seed(events, source="nasdaq", day=day)


def test_book_e_skips_entries_inside_earnings_window_only(eng, tmp_path, monkeypatch):
    """Same Live signals; no new entry when either stock leg is inside ±1 session of earnings. Open trades stay open."""
    from spreadgrid import earnings_cal as EC
    se, = SH.attach(eng, str(tmp_path / "sa.db"), None, [E_CFG])
    _seed_earn(se, {"MU": [dict(date="2026-12-01", hour=16)]}, day=date(2026, 12, 1))  # AMC: blocks 12-01 and 12-02
    # pin the session date to 2026-12-01 regardless of the bar label
    monkeypatch.setattr(se, "_session_day", lambda: date(2026, 12, 1))
    bs = {b.a: b for b in eng.books.values()}
    mu = bs["MU"]
    other = next(b for b in eng.books.values() if b.a != "MU")
    sig = {b.key: 0.1 for b in eng.books.values()}
    sig[mu.key] = -2.5
    sig[other.key] = -2.5
    _bar(eng, monkeypatch, sig, 0)
    assert mu.side == 1 and se.pos[mu.key].side == 0 and "earnings skip" in se.pos[mu.key].block
    assert se.pos[other.key].side == 1                                  # other name is not in the window
    # once open, E does not flatten just because earnings start
    monkeypatch.setattr(se, "_session_day", lambda: date(2026, 12, 2))
    # bump the already-open "other" name into an earnings window: position stays
    se.earnings_cal().seed({"MU": [dict(date="2026-12-01", hour=16)], other.a: [dict(date="2026-12-02", hour=8)]},
                           day=date(2026, 12, 2))
    sig[mu.key] = -2.5
    _bar(eng, monkeypatch, sig, 1)
    assert se.pos[other.key].side == 1
    # after the window (AMC Tue 1st -> event session Wed 2nd -> clear on Fri 4th), MU may enter
    monkeypatch.setattr(se, "_session_day", lambda: date(2026, 12, 4))
    _bar(eng, monkeypatch, sig, 2)
    assert se.pos[mu.key].side == 1
    se.publish()
    st = se.j.kv("sh_live")["earnings"]
    assert st["status"] == "ok" and st["source"] == "nasdaq" and not st["fail_open"]
    # live book was never blocked by earnings
    assert mu.side == 1 and "earnings" not in (mu.block or "")


def test_book_e_follows_live_universe_and_fail_opens(eng, tmp_path, monkeypatch):
    """E mirrors Live's universe (core-17 only while Live is); calendar down => no earnings blocks."""
    from tests.test_statarb_live import _scanner_book
    from spreadgrid import earnings_cal as EC
    eng.live_entries = "core"
    se, = SH.attach(eng, str(tmp_path / "sa.db"), None, [E_CFG])
    # unavailable calendar (no seed): fail-open
    EC.reset()
    se._earn = EC.Calendar(tmp_path / "empty_cal.json",
                           fetcher=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    sc = _scanner_book(eng)
    core = next(b for b in eng.books.values() if b.key in eng.core)
    sig = {b.key: 0.1 for b in eng.books.values()}
    sig[core.key] = -2.5
    sig[sc.key] = -2.5
    _bar(eng, monkeypatch, sig, 0)
    assert core.side == 1 and sc.side == 0
    assert se.pos[core.key].side == 1                                   # fail-open, core still taken
    assert se.pos[sc.key].side == 0 and "core-17" in se.pos[sc.key].block
    se.publish()
    assert se.j.kv("sh_live")["earnings"]["fail_open"] is True


G_CFG = {"id": "G", "label": "G", "universe": "core+extra", "max_open": 12}


def test_book_g_trades_extra_pairs_live_and_a_never_do(tmp_path, monkeypatch):
    """Extra pairs (rules extra_pairs) are signal-only for Live and A-E; book G trades core + extra, max 12 open."""
    from tests.test_statarb_live import rules
    r = rules(max_open=8, max_gross=1e9)
    r["extra_pairs"] = [dict(a=f"X{i}", b="QQQ", coin_a=f"xyz:X{i}") for i in range(12)]
    e = L.StatArbEngine(str(tmp_path / "sa.db"), rules=r, factors={}, fetch_mids_fn=lambda: {},
                        fetch_candles_fn=lambda *a: {}, seed_csv=tmp_path / "none.csv")
    for b in e.books.values():
        e.mids[b.a], e.mids[b.b] = 100.0, 500.0
        b.last_beta = 1.0
    import time as _t
    e.mid_ts = _t.time()
    assert len(e.extra) == 12 and all(e.books[k].status == "extra" for k in e.extra)
    sa, sg = SH.attach(e, str(tmp_path / "sa.db"), None, [A_CFG, G_CFG])
    assert sg.risk.cfg["max_open"] == 12 and sa.risk.cfg["max_open"] == 8
    sig = {k: -2.5 for k in e.books}
    _bar(e, monkeypatch, sig, 0)
    assert all(e.books[k].side == 0 and "G-only" in e.books[k].block for k in e.extra)
    assert not any(sa.book(e.books[k]).side for k in e.extra)
    assert sum(1 for b in sg.pos.values() if b.side) == 12
    assert any(sg.pos[k].side for k in e.extra if k in sg.pos)
    # restart keeps the extra status
    e.save()
    e2 = L.StatArbEngine(str(tmp_path / "sa.db"), rules=r, factors={}, fetch_mids_fn=lambda: {},
                         fetch_candles_fn=lambda *a: {}, seed_csv=tmp_path / "none.csv")
    assert e2.restore() and all(e2.books[k].status == "extra" for k in e2.extra) and not e2.risk.kill
