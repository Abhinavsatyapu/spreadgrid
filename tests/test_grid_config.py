import json
import math

import numpy as np
import pytest

from spreadgrid import grid_config as gc
from spreadgrid.grid_live import GridBook, GridLive


def test_validation_ranges_and_types():
    ok, e = gc.validate("MU", "rule_60m", {"step": 0.01, "step_mode": "pct", "target": 8, "stop": 0, "max_levels": 4, "enabled": True})
    assert not e and ok["step"] == 0.01 and ok["max_levels"] == 4
    bad = [({"step": 0.5, "step_mode": "pct"}, "step"), ({"step": 500, "step_mode": "usd"}, "step"),
           ({"target": 0}, "target"), ({"target": "abc"}, "number"), ({"max_levels": 2.5}, "whole"),
           ({"max_levels": 50}, "max_levels"), ({"stop": 0.01}, "stop"), ({"enabled": "yes"}, "enabled"),
           ({"target": float("nan")}, "finite"), ({"step_mode": "bp", "step": 1}, "step_mode"), ({"evil": 1}, "unknown")]
    for upd, word in bad:
        _, e = gc.validate("MU", "rule_60m", upd)
        assert e and any(word in x for x in e), (upd, e)
    _, e = gc.validate("XXX", "rule_60m", {})
    assert e
    _, e = gc.validate("MU", "nope", {})
    assert e


def test_apply_update_versions_and_changelog(tmp_path):
    cfg = gc.fresh()
    v0 = cfg["version"]
    cfg, e = gc.apply_update(cfg, "AMD", "rule_fast", {"target": 6.0, "step": 4.0, "step_mode": "usd"})
    assert not e and cfg["version"] == v0 + 1
    ch = cfg["changelog"][-1]
    assert ch["ticker"] == "AMD" and ch["changes"]["target"] == [4.0, 6.0] and ch["changes"]["step_mode"] == ["pct", "usd"]
    cfg, e = gc.apply_update(cfg, "AMD", "rule_fast", {"target": 6.0})
    assert e == ["no change"]
    cfg, e = gc.apply_update(cfg, "AMD", "rule_fast", {"step_mode": "pct"})
    assert e and "step" in e[0]                         # mode change needs a step in the new units
    cfg, e = gc.request_reanchor(cfg, "*", "rule_60m")
    assert not e and all(cfg["pairs"][t]["rule_60m"]["reanchor_seq"] == 1 for t in gc.TICKERS)
    p = tmp_path / "g.json"
    gc.save(cfg, p)
    assert json.loads(p.read_text())["version"] == cfg["version"]


def _book():
    return GridBook("MU", "rule_fast", 0.01, 4.0, 4, 0.0)


def test_hot_reload_new_levels_only_unless_apply_to_open():
    b = _book()
    b.on_bar(300, 600, math.nan, math.nan, 0, "t0")          # anchor 600
    b.on_bar(306, 606.2, 300, 600, 0, "t1")                 # crosses +1 (606) -> pair opens, target $4
    assert list(b.slots) == [1] and b.slots[1]["tg"] == 4.0
    b.configure({"target": 9.0}, version=2, ts="t2")
    assert b.target == 9.0 and b.slots[1]["tg"] == 4.0      # open pair keeps its entry target
    b.configure({"apply_open_seq": 1}, version=3, ts="t3")
    assert b.slots[1]["tg"] == 9.0                           # 'apply to open'
    assert abs(b.mark["equity"] - b.equity()) < 1e-12        # P&L since change resets on change


def test_disable_reanchor_and_ladder_change_keep_open_pairs():
    b = _book()
    b.on_bar(300, 600, math.nan, math.nan, 0, "t0")
    b.on_bar(306, 606.2, 300, 600, 0, "t1")
    b.configure({"enabled": False}, ts="t2")
    b.on_bar(312, 612.5, 306, 606.2, 0, "t3")                # +2 crossed but disabled: no new pair
    assert list(b.slots) == [1]
    b.configure({"enabled": True, "reanchor_seq": 1}, ts="t4")
    b.on_bar(312, 612.6, 312, 612.5, 0, "t5")                # re-anchor at 612.6; open pair carried
    assert b.A == 612.6 and not b.slots and len(b.carry) == 1
    b.configure({"step": 2.0, "step_mode": "usd"}, ts="t6")
    assert b.level_px(1) == 614.6
    st = b.state()
    b2 = _book(); b2.restore(st)
    assert b2.step_mode == "usd" and len(b2.carry) == 1 and b2.A == 612.6


def test_engine_hot_reloads_config_file_without_restart(tmp_path, monkeypatch):
    p = tmp_path / "grid_pairs.json"
    monkeypatch.setattr(gc, "PATH", p)
    gc.save(gc.fresh(), p)
    g = GridLive(str(tmp_path / "j.db"), ["MU", "AMD"], {"QQQ": 1.0})
    b = next(x for x in g.books if x.key == "MU|rule_fast")
    assert b.target == 4.0
    cfg, e = gc.apply_update(gc.load(p), "MU", "rule_fast", {"target": 7.5, "enabled": False})
    assert not e
    import os, time
    gc.save(cfg, p)
    os.utime(p, (time.time() + 5, time.time() + 5))         # make sure mtime differs on fast filesystems
    assert g.reload_config("now")
    assert b.target == 7.5 and b.enabled is False
    assert g.j.kv("grid_config_applied")["version"] == cfg["version"]
    bad = gc.load(p); bad["pairs"]["MU"]["rule_fast"]["target"] = -1   # hand-edited bad file is rejected per pair
    gc.save(bad, p); os.utime(p, (time.time() + 9, time.time() + 9))
    g.reload_config("later")
    assert b.target == 7.5


def test_edit_endpoint_protection(monkeypatch):
    from spreadgrid.dashboard import server
    h = server.Handler.__new__(server.Handler)
    h.admin_password = ""
    h.guest_password = ""
    h.client_address = ("10.0.0.5", 1)
    h.headers = {"X-SG-Edit": "1", "Content-Type": "application/json"}
    assert "local-only" in h._edit_ok()
    h.client_address = ("127.0.0.1", 1)
    assert h._edit_ok() is None
    h.headers = {"Content-Type": "application/json"}
    assert "X-SG-Edit" in h._edit_ok()
    h.headers = {"X-SG-Edit": "1", "Content-Type": "application/json", "Origin": "http://evil.example", "Host": "127.0.0.1:8091"}
    assert "cross-origin" in h._edit_ok()
