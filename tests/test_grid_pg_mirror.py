"""GridPgMirror round trip (needs a scratch Postgres: SG_TEST_PG_URL=postgresql://...; skipped otherwise)."""
import json
import os
import sqlite3

import pytest

URL = os.environ.get("SG_TEST_PG_URL")
pytestmark = pytest.mark.skipif(not URL, reason="SG_TEST_PG_URL not set")


def test_round_trip(tmp_path, monkeypatch):
    from spreadgrid import grid_config
    from spreadgrid.persist import GridPgMirror
    monkeypatch.setattr(grid_config, "PATH", tmp_path / "grid_pairs.json")
    grid_config.save({**grid_config.fresh(), "version": 7})
    ns = f"test_{os.getpid()}"
    src = tmp_path / "a.db"
    m = GridPgMirror(URL, ns)
    m.restore(str(src))                                   # creates the schema
    db = sqlite3.connect(src)
    db.execute("INSERT INTO kv VALUES('grid_state', ?)", (json.dumps({"count": 3}),))
    db.execute("INSERT INTO trades(id,ts,data) VALUES(1,'2026-11-30T00:00:00','{\"pnl\":1.5}')")
    db.execute("INSERT INTO equity VALUES('2026-11-30T00:00:00','MU|rule_60m',1.5)")
    db.execute("INSERT INTO bars VALUES('2026-11-30T00:00:00','{\"q\":1}')")
    db.commit()
    m.push(db)
    grid_config.PATH.unlink()
    dst = tmp_path / "b.db"
    out = GridPgMirror(URL, ns).restore(str(dst))
    assert out == {"keys": 2, "trades": 1, "equity": 1, "bars": 1, "config": True}
    d = sqlite3.connect(dst)
    assert json.loads(d.execute("SELECT v FROM kv WHERE k='grid_state'").fetchone()[0]) == {"count": 3}
    assert grid_config.load()["version"] == 7
    with m.conn.cursor() as c:
        for t in ("sg_grid_kv", "sg_grid_trades", "sg_grid_equity", "sg_grid_bars"):
            c.execute(f"DELETE FROM {t} WHERE ns=%s", (ns,))
