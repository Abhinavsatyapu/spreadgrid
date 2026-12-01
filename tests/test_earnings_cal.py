"""Earnings calendar + the ±1 session window used by paper book E. No network."""
from datetime import date, timedelta

import pytest

from spreadgrid import earnings_cal as EC


def test_amc_blocks_report_day_and_next_session():
    # NVDA after close Tuesday 2026-11-17 -> event session Wed 18; window is Tue 17 and Wed 18.
    d, h = date(2026, 11, 17), 16
    w = EC.window(d, h, 1, 1)
    assert w == {date(2026, 11, 17), date(2026, 11, 18), date(2026, 11, 19)}
    assert date(2026, 11, 16) not in w and date(2026, 11, 20) not in w


def test_bmo_blocks_previous_session_and_report_day():
    d, h = date(2026, 12, 2), 8          # Wednesday BMO
    w = EC.window(d, h, 1, 1)
    assert w == {date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)}


def test_friday_amc_skips_weekend_to_monday():
    w = EC.window(date(2026, 12, 4), 16, 1, 1)     # Friday AMC
    assert w == {date(2026, 12, 4), date(2026, 12, 7), date(2026, 12, 8)}


def test_unknown_hour_treated_as_same_session():
    assert EC.event_session(date(2026, 12, 2), 9) == date(2026, 12, 2)
    assert date(2026, 12, 1) in EC.window(date(2026, 12, 2), None, 1, 1)


def test_holiday_is_not_a_session():
    # 2026-11-26 is Thanksgiving; a Wednesday AMC (25th) windows Thu->Fri would be wrong.
    w = EC.window(date(2026, 11, 25), 16, 1, 1)
    assert date(2026, 11, 26) not in w
    assert w == {date(2026, 11, 25), date(2026, 11, 27), date(2026, 11, 30)}


def test_fail_open_when_unavailable(tmp_path):
    cal = EC.Calendar(tmp_path / "cal.json", fetcher=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert cal.status == "unavailable"
    assert cal.blocked("MU", date(2026, 12, 2)) == ""
    assert cal.pair_block("MU", "QQQ", date(2026, 12, 2)) == ""
    st = cal.status_payload(["MU", "QQQ"], date(2026, 12, 2))
    assert st["fail_open"] and st["status"] == "unavailable" and st["blocked_now"] == []


def test_seeded_calendar_blocks_and_ignores_qqq(tmp_path):
    cal = EC.Calendar(tmp_path / "cal.json")
    cal.seed({"MU": [dict(date="2026-12-02", hour=8)], "QQQ": [dict(date="2026-12-02", hour=8)]},
             source="nasdaq", day=date(2026, 12, 2))
    assert cal.status == "ok"
    assert "MU" in cal.blocked("MU", date(2026, 12, 1))
    assert cal.blocked("MU", date(2026, 12, 4)) == ""
    assert cal.blocked("QQQ", date(2026, 12, 2)) == ""          # ETF legs are never blocked
    assert "MU" in cal.pair_block("MU", "QQQ", date(2026, 12, 2))
    st = cal.status_payload(["MU", "AMD", "QQQ"], date(2026, 12, 2))
    assert st["blocked_now"] == ["MU"] and st["source"] == "nasdaq" and not st["fail_open"]


def test_stale_cache_is_used_until_it_is_too_old(tmp_path):
    cal = EC.Calendar(tmp_path / "cal.json")
    cal.seed({"MU": [dict(date="2026-12-02", hour=8)]}, day=date(2026, 12, 1))
    cal._classify(date(2026, 12, 2))
    assert cal.status == "stale"
    assert "MU" in cal.blocked("MU", date(2026, 12, 2))          # still trusted
    cal._classify(date(2026, 12, 1) + timedelta(days=EC.STALE_AFTER_DAYS + 1))
    assert cal.status == "unavailable"
    assert cal.blocked("MU", date(2026, 12, 2)) == ""            # fail-open once too old


def test_refresh_writes_cache_and_skips_network_when_fresh(tmp_path):
    calls = []

    def fetch(start, end, tickers):
        calls.append((start, end))
        return {"AMD": [dict(date="2026-12-03", hour=16)]}, "nasdaq"

    cal = EC.Calendar(tmp_path / "cal.json", fetcher=fetch)
    assert cal.refresh(date(2026, 12, 2)) and len(calls) == 1
    assert cal.status == "ok" and cal.asof_day == "2026-12-02"
    assert cal.refresh(date(2026, 12, 2)) and len(calls) == 1    # same day, no second fetch
    cal2 = EC.Calendar(tmp_path / "cal.json", fetcher=fetch)
    assert cal2.status == "ok" and cal2.events["AMD"][0]["date"] == "2026-12-03"


def test_nasdaq_parser_maps_session_times():
    def get(url):
        assert "2026-12-02" in url
        return {"data": {"rows": [
            {"symbol": "mu", "time": "time-pre-market"},
            {"symbol": "AMD", "time": "time-after-hours"},
            {"symbol": "INTC", "time": "time-not-supplied"},
        ]}}
    ev = EC.fetch_nasdaq(date(2026, 12, 2), date(2026, 12, 2), get=get)
    assert ev["MU"][0]["hour"] == 8 and ev["AMD"][0]["hour"] == 16 and ev["INTC"][0]["hour"] == 9
