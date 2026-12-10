"""Replay engine of the /statarb comparison panel. Fixture = three real Live bars from the Render journal
(Dec 1 2026, first decision bars) with Live's own recorded results to compare against."""
import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from spreadgrid import statarb_compare as C

UTC = timezone.utc


@pytest.fixture(autouse=True)
def _reset_cmp_cache():
    C.reset_cache()
    yield
    C.reset_cache()

PX = {  # label -> px
    "2026-12-01T14:30:00+00:00": dict(BE=222.115, MU=685.029052, IREN=16.320033, SNDK=86.267314, QQQ=661.179659, TLT=80.066969),
    "2026-12-01T15:30:00+00:00": dict(BE=223.765, MU=703.654698, IREN=16.235189, SNDK=88.085939, QQQ=666.760312, TLT=79.880609),
    "2026-12-01T16:30:00+00:00": dict(BE=225.155, MU=709.279397, IREN=16.544121, SNDK=88.538606, QQQ=666.626571, TLT=79.899595),
}
SIG = {
    "2026-12-01T14:30:00+00:00": {"BE/MU": [5.946341, 1.125521, -1.9], "BE/QQQ": [6.692359, 3.162718, -15.1], "IREN/SNDK": [3.712003, 0.90391, -1.2], "MU/QQQ": [-1.02, 2.5, -9.7]},
    "2026-12-01T15:30:00+00:00": {"BE/MU": [4.499775, 1.123302, -1.9], "BE/QQQ": [4.874196, 3.156248, -15.1], "IREN/SNDK": [2.905859, 0.901994, -1.2], "MU/QQQ": [-0.80, 2.5, -9.7]},
    "2026-12-01T16:30:00+00:00": {"BE/MU": [4.076723, 1.156846, -2.1], "BE/QQQ": [4.415641, 3.237269, -15.6], "IREN/SNDK": [2.886613, 0.931827, -1.3], "MU/QQQ": [-0.69, 2.5, -9.8]},
}
BOND = {"2026-12-01T14:30:00+00:00": -0.2786, "2026-12-01T15:30:00+00:00": -0.2809, "2026-12-01T16:30:00+00:00": -0.3447}
# Live's recorded ML probabilities on its own entries at the first bar
EVENTS = [dict(type="open", ts="2026-12-01T15:30:33+00:00", pair="BE/QQQ", side=-1, ml_p=0.266976, hl=26.5),
          dict(type="open", ts="2026-12-01T15:30:33+00:00", pair="BE/MU", side=-1, ml_p=0.216677, hl=26.2),
          dict(type="open", ts="2026-12-01T15:30:33+00:00", pair="IREN/SNDK", side=-1, ml_p=0.756954, hl=60.1),
          dict(type="scan", ts="2026-11-30T17:31:42+00:00", action="added", key="BE/MU", stats=dict(p=.002, hl=19, hurst=.3, corr=.68)),
          dict(type="scan", ts="2026-11-30T17:31:42+00:00", action="added", key="IREN/SNDK", stats=dict(p=.046, hl=36, hurst=.41, corr=.64))]


def data(liq=None, events=EVENTS):
    rules = C._load_rules()
    bars = [dict(label=l, t=C.close_for_label(l, 60), px=PX[l], sig=SIG[l], bond=BOND[l]) for l in PX]
    return C.LiveData(rules, C.load_cfg(), bars, events, liq or {})


def test_close_for_label_and_t0():
    d = data()
    assert d.bars[0]["t"] == datetime(2026, 12, 1, 15, 30, tzinfo=UTC)
    assert C.close_for_label("2026-12-01T20:30:00+00:00", 60) == datetime(2026, 12, 1, 21, 0, tzinfo=UTC)   # last half-hour bar
    assert C.close_for_label("2026-12-01T18:30:00+00:00", 30) == datetime(2026, 12, 1, 19, 0, tzinfo=UTC)


def test_replay_reproduces_live_journal():
    d = data()
    r = C.replay_hourly({}, d, d.bars[0]["t"], d.bars[-1]["t"])
    eq = dict(r["eq"][1:])
    # Live's journal: equity -2.1625 after bar 1; BE/QQQ + BE/MU stopped on bar 2 (z 4.87 / 4.50 >= 4)
    assert eq["2026-12-01T15:30:00+00:00"] == pytest.approx(-2.1625, abs=0.03)
    stops = [t for t in r["trades"] if t["reason"] == "z stop"]
    assert {t["pair"] for t in stops} == {"BE/QQQ", "BE/MU"}
    assert eq["2026-12-01T16:30:00+00:00"] == pytest.approx(23.35, abs=0.15)      # incl. IREN/SNDK mark; before settlement costs
    # no re-entry on bar 3: BE/QQQ and BE/MU are in cool-down after the stop (z still > 2)
    assert not [t for t in r["carried"] if t["pair"] in ("BE/QQQ", "BE/MU")]
    assert [t["pair"] for t in r["carried"]] == ["IREN/SNDK"]
    assert r["missing"] == [] and r["bars_used"] == 3


def test_book_a_wider_stop_holds_through_bar2():
    d = data()
    r = C.replay_hourly(dict(z_stop=5.0, tk=6.0), d, d.bars[0]["t"], d.bars[-1]["t"])
    assert not r["trades"]                                  # z 4.87 < 5: nothing stopped
    assert {t["pair"] for t in r["carried"]} == {"BE/QQQ", "BE/MU", "IREN/SNDK"}


def test_book_b_ml_gate_uses_recorded_probability_only():
    d = data()
    r = C.replay_hourly(dict(ml_min=0.5, ml_fallback="rule"), d, d.bars[0]["t"], d.bars[-1]["t"])
    assert [t["pair"] for t in r["carried"]] == ["IREN/SNDK"]   # BE/QQQ p=.27, BE/MU p=.22 vetoed; IREN/SNDK p=.76 taken
    assert r["gates"].get("ML veto") == 2
    d2 = data(events=[e for e in EVENTS if e["type"] != "open"])
    r2 = C.replay_hourly(dict(ml_min=0.5), d2, d2.bars[0]["t"], d2.bars[-1]["t"])
    assert not r2["carried"] and r2["gates"].get("ML p unknown", 0) >= 1      # no probability on record -> no trade


def test_book_d_gates_scanner_pairs_not_core():
    cfg = dict(liq_gate="strict", q_max_p=0.01, q_max_hl=60.0, q_max_hurst=0.4, q_min_corr=0.7)
    d = data(liq={"BE/MU": "thin", "IREN/SNDK": "ok"})
    r = C.replay_hourly(cfg, d, d.bars[0]["t"], d.bars[-1]["t"])
    assert {t["pair"] for t in r["trades"] + r["carried"]} == {"BE/QQQ"}      # core pair trades; scanner pairs gated out
    assert r["gates"].get("liquidity gate", 0) >= 1


def test_book_e_follows_live_universe():
    cfgs = [{"from": "2026-12-01T15:00:00+00:00", "live_entries": "core"}]
    d = data()
    d.cfg = dict(d.cfg, live_entries_changes=cfgs)
    r = C.replay_hourly(dict(follow_live=True), d, d.bars[0]["t"], d.bars[-1]["t"])
    assert {t["pair"] for t in r["trades"] + r["carried"]} == {"BE/QQQ"}


def test_missing_bar_is_reported_not_invented():
    d = data()
    d.bars = [b for b in d.bars if not b["label"].startswith("2026-12-01T15:30")]
    r = C.replay_hourly({}, d, d.bars[0]["t"], datetime(2026, 12, 1, 17, 30, tzinfo=UTC))
    assert r["missing"] == ["2026-12-01T16:30:00+00:00"] and r["bars_used"] == 2


def test_metrics_rank_and_sharpe_placeholder():
    eq = [(1, 0.0), (2, 10.0), (3, -5.0)]
    m = C.metrics([dict(pnl=10.0), dict(pnl=-4.0)], eq, 12000.0, 5, 1)
    assert m["win_pct"] == 50.0 and m["pf"] == 2.5 and m["sharpe"] is None and m["max_dd"] == -15.0
    assert m["ret_pct"] == pytest.approx(-0.0417, abs=1e-3)
    rows = [dict(id="a", stats=dict(net=5, max_dd=-1, trades=0)), dict(id="b", stats=dict(net=9, max_dd=-3, trades=0))]
    basis = C.rank_books(rows)
    assert basis.startswith("net $") and [r["id"] for r in rows] == ["b", "a"] and rows[0]["place"] == 1


def test_build_end_to_end_on_journals(tmp_path):
    from spreadgrid.statarb_live import Journal
    live = tmp_path / "statarb_paper.db"
    j = Journal(str(live))
    d = data()
    for b in d.bars:
        j.db.execute("INSERT INTO bars VALUES(?,?)", (b["label"], json.dumps(dict(px=b["px"], sig=b["sig"], bond_corr=b["bond"]))))
    j.db.execute("INSERT INTO equity VALUES(?,?,?)", ("2026-12-01T16:30:49+00:00", "total", 23.35))
    j.db.commit()
    sh = Journal(str(tmp_path / "statarb_shadow_A.db"))
    sh.event("shadow", ts="2026-12-01T16:52:17+00:00", action="start", id="A")
    sh.db.execute("INSERT INTO equity VALUES(?,?,?)", ("2026-12-01T17:30:55+00:00", "total", -2.0))
    sh.db.commit()
    cfgs = [dict(id="A", label="A: wide", z_stop=5.0, tk=6.0), dict(id="E", label="E")]
    p = C.build(live, cfgs)
    assert p["t0"] == "2026-12-01T15:30:00+00:00" and p["pending"] == ["E"]
    ids = [b["id"] for b in p["books"]]
    assert set(ids) == {"live", "A"}
    a = next(b for b in p["books"] if b["id"] == "A")
    assert a["replay"]["bars_used"] == 2 and a["replay"]["to_t"] == "2026-12-01T16:52:17+00:00"
    assert a["rp_until"] is not None and a["eq"][-1][1] == pytest.approx(a["replay"]["base"] - 2.0, abs=0.01)
    assert C.payload(live, cfgs)["v"]
    # the journals are untouched (read-only access)
    assert sqlite3.connect(str(live)).execute("SELECT count(*) FROM bars").fetchone()[0] == 3


def test_payload_rebuilds_when_a_new_equity_point_arrives(tmp_path):
    """The dashboard cache must not sit on a TTL after a bar or mark lands — a new equity row forces a rebuild."""
    from spreadgrid.statarb_live import Journal
    live = tmp_path / "statarb_paper.db"
    j = Journal(str(live))
    d = data()
    for b in d.bars:
        j.db.execute("INSERT INTO bars VALUES(?,?)", (b["label"], json.dumps(dict(px=b["px"], sig=b["sig"], bond_corr=b["bond"]))))
    j.db.execute("INSERT INTO equity VALUES(?,?,?)", ("2026-12-01T16:30:49+00:00", "total", 23.35))
    j.db.commit()
    sh = Journal(str(tmp_path / "statarb_shadow_A.db"))
    sh.event("shadow", ts="2026-12-01T16:52:17+00:00", action="start", id="A")
    sh.db.execute("INSERT INTO equity VALUES(?,?,?)", ("2026-12-01T17:30:55+00:00", "total", -2.0))
    sh.db.commit()
    cfgs = [dict(id="A", label="A: wide", z_stop=5.0, tk=6.0)]
    p1 = C.payload(live, cfgs)
    v1 = p1["v"]
    a1 = next(b for b in p1["books"] if b["id"] == "A")
    # unchanged journals → same version, light payload
    p2 = C.payload(live, cfgs, have=v1)
    assert p2.get("same") is True and p2["v"] == v1
    # a new equity mark on A must bust the cache (as a new bar would)
    sh.db.execute("INSERT INTO equity VALUES(?,?,?)", ("2026-12-01T18:30:55+00:00", "total", -9.5))
    sh.db.commit()
    p3 = C.payload(live, cfgs, have=v1)
    assert not p3.get("same"), "new equity row must rebuild, not serve the cached payload"
    a3 = next(b for b in p3["books"] if b["id"] == "A")
    assert a3["eq"][-1][1] == pytest.approx(a1["replay"]["base"] - 9.5, abs=0.01)
    assert a3["stats"]["net"] == pytest.approx(a1["replay"]["base"] - 9.5, abs=0.01)


def test_dashboard_has_no_own_start_toggle():
    html = open("spreadgrid/dashboard/statarb.html").read()
    js = open("spreadgrid/dashboard/statarb_compare.js").read()
    assert "Own start" not in html and "data-m=\"own\"" not in html and "CMPM" not in html
    assert "Own start" not in js
    assert "from Live start" in html and "REPLAYED+REAL" in html
    assert "window.SGCMPtick" in js



def test_book_g_replay_rebuilds_extra_signals_and_only_g_trades_them():
    """Bars recorded before G existed carry no signals for the extra pairs: the comparison rebuilds them from the
    research seed + recorded prices (same Kalman beta / z as the engine), and only a core+extra book uses them."""
    import pandas as pd
    from spreadgrid import statarb2 as S
    rules = C._load_rules()
    seed = C.ROOT / "data/intraday/close_60m.csv.gz"
    df = pd.read_csv(seed, index_col=0, parse_dates=True)
    extra = sorted(f"{p['a']}/{p['b']}" for p in rules["extra_pairs"])
    tail = df.iloc[-120:]
    bars = [dict(label=ts.tz_convert("UTC").isoformat(), t=ts.tz_convert("UTC").to_pydatetime() + timedelta(hours=1),
                 px={c: float(r[c]) for c in df.columns if r[c] == r[c]}, sig={}, bond=-0.3) for ts, r in tail.iterrows()]
    d = C.LiveData(rules, C.load_cfg(), bars, [], {})
    d.fill_extra(seed)
    assert d.extra_filled >= 12 * 100
    k = extra[0]
    a, b = k.split("/")
    x, y = np.log(df[a].ffill(limit=3).to_numpy()), np.log(df[b].ffill(limit=3).to_numpy())
    beta = S.BETA_FN["ret_kalman"](x, y, 140)
    z = S.zscore(x, y, beta, 70)
    assert d.bars[-1]["sig"][k][0] == pytest.approx(z[-1], abs=0.05)   # seed is trimmed to the engine's 2,500 bars
    t0, t1 = d.bars[0]["t"], d.bars[-1]["t"]
    g = C.replay_hourly({"universe": "core+extra", "max_open": 12}, d, t0, t1)
    live = C.replay_hourly({}, d, t0, t1)
    pairs = lambda r: {t["pair"] for t in r["trades"] + r["carried"]}  # noqa: E731
    assert pairs(g) & set(extra) and not pairs(live) & set(extra)
    assert any("extra-pair signals rebuilt" in s for s in g["approx"])



def test_book_g_replay_skips_pairs_without_recorded_prices():
    """Live bars recorded before G existed may lack an extra symbol's price: no signal, no trade, no crash
    (the dashboard showed NO REPLAY with KeyError 'SMH')."""
    d = data()
    d.fill_extra()
    assert not any(k in b["sig"] for b in d.bars for k in d.extra)
    r = C.replay_hourly({"universe": "core+extra", "max_open": 12}, d, d.bars[0]["t"], d.bars[-1]["t"])
    assert r["bars_used"] == 3


import numpy as np  # noqa: E402
