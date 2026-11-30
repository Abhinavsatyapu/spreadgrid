"""Dashboard API + live-engine replay + gate details."""
import gzip
import json
import os
import sys
import threading
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)


@pytest.fixture(scope="module")
def replay_db(tmp_path_factory):
    from spreadgrid.perp_live import PerpParams
    from spreadgrid.replay import replay
    db = str(tmp_path_factory.mktemp("rp") / "perp_replay.db")
    e = replay(db, "2026-06-01", "2026-11-27", PerpParams(sizing="notional", unit=10_000),
               tickers=["MU", "AMD", "NVDA", "WDC", "STX", "AAPL", "TSLA"])
    return db, e


def test_replay_runs_live_engine_and_journals(replay_db):
    db, e = replay_db
    assert e.live["board"] and e.live["risk"]["max_drawdown_pct"] > 0
    for t in e.trades:                                   # next-close timing: opened at 15:59 NY, never same tick as signal
        assert t["opened"] < t["closed"]
    # equity the risk manager sees includes funding (paper book alone does not)
    assert abs(e.funding_total() - sum(t.get("funding", 0) for t in e.trades)
               - sum(p.funding for p in e.pairs.values() if p.status in ("open", "exit_pending"))) < 1e-9


def test_gate_reports_active_days():
    import pandas as pd
    from spreadgrid.perp_gate import compute_gate
    px = pd.read_csv("data/universe/close_1d.csv", index_col=0, parse_dates=True)
    g = compute_gate(px, ["MU", "AMD", "CRWD"], asof="2026-11-27")
    assert set(g["active_days"]) <= set(g["trailing_sharpe"])
    for t in g["allowed"]:
        assert g["trailing_sharpe"][t] >= 0.3 and g["active_days"][t] > 756


def test_desk_api_and_research_bundle(replay_db):
    from spreadgrid.dashboard.server import serve
    db, _ = replay_db
    srv = serve([db], port=0, results_dir="results", host="127.0.0.1")
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        html = urllib.request.urlopen(base + "/desk").read().decode()
        assert "Universe monitor" in html and "Research" in html
        d = json.loads(urllib.request.urlopen(base + "/api/desk").read())
        assert d["replay"]["start"] == "2026-06-01" and d["live"]["board"]
        assert "risk" in d["live"] and "ml" in d and "trades" in d and "active_days" in d["gate"]
        req = urllib.request.Request(base + "/api/research", headers={"Accept-Encoding": "gzip"})
        r = urllib.request.urlopen(req)
        body = r.read()
        assert r.headers.get("Content-Encoding") == "gzip"
        R = json.loads(gzip.decompress(body))
        assert R["final"]["table"][0]["name"].startswith("CURRENT") and R["universe"]["n_mapped"] >= 90
        assert "NaN" not in gzip.decompress(body).decode()
        # redirect: a perp book lands on the desk
        assert urllib.request.urlopen(base + "/").geturl().endswith("/desk")
    finally:
        srv.shutdown()
