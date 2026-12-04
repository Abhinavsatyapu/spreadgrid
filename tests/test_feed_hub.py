"""Shared REST feed (Render): exact trade-count clock from 1m candles, backoff, staleness, grid run_rest."""
import threading
import urllib.error

import pytest

from spreadgrid import feed_hub as FH
from spreadgrid.grid_live import BOND_COIN, CLOCK_COIN, PAIRS, GridLive


class Fake:
    def __init__(self):
        self.t = 1_800_000_000.0
        self.candles = {}          # minute ms -> (n, close)
        self.mids = {CLOCK_COIN: 27000.0, BOND_COIN: 85.0, PAIRS["MU"]: 700.0}
        self.fail = None
        self.calls = []

    def now(self):
        return self.t

    def post(self, body):
        self.calls.append(body["type"])
        if self.fail:
            raise self.fail
        if body["type"] == "allMids":
            return {k: str(v) for k, v in self.mids.items() if k.startswith(body["dex"] + ":")}
        r = body["req"]
        return [{"t": m, "T": m + 59999, "c": str(c), "n": n} for m, (n, c) in sorted(self.candles.items())
                if r["startTime"] <= m <= r["endTime"]]


def hub(f):
    return FH.FeedHub(dexes=("xyz",), post=f.post, clock=f.now)


def minute(f):
    return int(f.t * 1000) // 60000 * 60000


def test_clock_counts_new_trades_exactly():
    f = Fake(); h = hub(f)
    m0 = minute(f)
    f.candles[m0] = (40, 27000.0)
    h.poll_clock()
    assert h.drain() == []                                  # baseline: trades before start are not counted
    f.t += 6; f.candles[m0] = (47, 27010.0)
    h.poll_clock()
    q = h.drain()
    assert len(q) == 7 and all(x["coin"] == CLOCK_COIN and x["px"] == 27010.0 for x in q)
    f.t += 60; m1 = minute(f)
    f.candles[m0] = (50, 27012.0); f.candles[m1] = (4, 27020.0)    # minute rollover: tail of m0 + new m1
    h.poll_clock()
    q = h.drain()
    assert len(q) == 7 and [x["px"] for x in q] == [27012.0] * 3 + [27020.0] * 4
    assert h.trades_counted == 14


def test_gap_does_not_replay_backlog_and_backoff():
    f = Fake(); h = hub(f)
    f.candles[minute(f)] = (10, 1.0)
    h.poll_clock()
    f.t += FH.GAP_S + 10
    f.candles[minute(f)] = (90, 1.0)
    h.poll_clock()
    assert h.drain() == []                                  # outage: like a websocket, missed trades not counted
    f.fail = urllib.error.HTTPError("u", 429, "rate", {}, None)
    h.poll_mids()
    assert h.rate_limited == 1 and h.errors["mids"] == 1 and not h.bo["mids"].ready()


def test_mids_shared_and_stale():
    f = Fake(); h = hub(f)
    with pytest.raises(RuntimeError):
        h.fetch_mids()
    h.poll_mids()
    assert h.fetch_mids()[PAIRS["MU"]] == 700.0
    f.t += FH.STALE_S + 1
    with pytest.raises(RuntimeError):
        h.fetch_mids()
    st = h.status([CLOCK_COIN])
    assert st["websockets"] == 0 and st["weight_per_min"] == 2 and st["kind"] == "rest"


def test_step_schedule_weight_budget():
    f = Fake(); h = hub(f)
    f.candles[minute(f)] = (1, 1.0)
    for _ in range(120):                                    # 60 s of 0.5 s ticks
        h.step(); f.t += 0.5
    w = sum(FH.WEIGHT[c] for c in f.calls)
    assert w <= 300 and f.calls.count("candleSnapshot") <= 11


def test_grid_run_rest_bars_on_100_trades(tmp_path):
    f = Fake(); h = hub(f)
    g = GridLive(str(tmp_path / "j.db"), ["MU"], {"QQQ": 1.0})
    h.poll_mids()
    h._queue = [{"coin": CLOCK_COIN, "px": 27000.0, "time": 1}] * 250
    stop = threading.Event()
    calls = {"n": 0}
    orig = h.drain

    def drain():
        calls["n"] += 1
        if calls["n"] > 1:
            stop.set()
        return orig()
    h.drain = drain
    g.run_rest(h, stop, tick_s=0)
    assert g.count == 250 and g.count // g.bar_n == 2
    assert g.px["MU"] == 700.0 and g.bond == 85.0 and g.q == 27000.0
    assert g.j.kv("grid_live")["bars"] == 2


# ---------------------------------------------------------------- websocket mids (low latency, REST fallback)
def test_ws_push_updates_mids_and_suppresses_rest():
    f = Fake(); h = hub(f)
    h.on_ws_message('{"channel":"allMids","data":{"mids":{"xyz:MU":"701.5","xyz:XYZ100":"27001"}}}')
    assert h.mids["xyz:MU"] == 701.5 and h.mids_src == "websocket" and h.ws_msgs == 1
    assert h.price_age() == 0.0
    f.calls.clear(); f.t += 3
    h.step()
    assert "allMids" not in f.calls                       # socket fresh: no REST mids poll
    assert h.status()["kind"] == "websocket"
    assert h.fetch_mids()["xyz:MU"] == 701.5


def test_ws_silent_falls_back_to_rest():
    f = Fake(); h = hub(f)
    h.on_ws_message({"channel": "allMids", "data": {"mids": {"xyz:MU": "701"}}})
    f.t += FH.WS_STALE_S + 0.1
    f.calls.clear()
    h.step()
    assert "allMids" in f.calls and h.mids_src == "rest" and h.status()["kind"] == "rest"


def test_ws_ignores_other_channels_and_bad_values():
    f = Fake(); h = hub(f)
    h.on_ws_message('{"channel":"subscriptionResponse","data":{}}')
    h.on_ws_message('not json')
    h.on_ws_message({"channel": "allMids", "data": {"mids": {"xyz:MU": "x"}}})
    assert h.ws_msgs == 0 and h.ws_ts == 0.0


def test_ws_refused_by_ip_limit_waits_then_retries():
    f = Fake(); h = hub(f)
    h.on_ws_error(Exception("Cannot open more than 15 connections"))
    assert h.ws_refused_until == f.t + FH.WS_RETRY_S
    assert h.status()["ws"]["refused_for_s"] == FH.WS_RETRY_S
