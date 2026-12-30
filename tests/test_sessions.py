"""Calendar, concurrency, migration and risk boundaries without a running broker."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import Mock

import pytest
from ib_async import ContFuture, ContractDetails, Future

from atlas.broker import future_delivery
from atlas.config import DEFAULT
from atlas.journal import Journal, exposure
from atlas.markets import RO, Blocked, clock, countdown, instrument, next_window

DAY = date(2026, 12, 30)
UNFILLED = "Entry cancelled or expired without fills"
SECS = ("STK", "CASH", "FUT")


@pytest.mark.parametrize(
    "when,sec,expected",
    [
        ("2026-12-29 16:44", "STK", "2026-12-29 16:30"),
        ("2026-12-29 16:45", "CASH", "2026-12-30 00:15"),
        ("2026-12-29 22:20", "CASH", "2026-12-30 00:15"),
        ("2026-12-29 23:30", "CASH", "2026-12-30 00:15"),
        ("2026-12-30 00:30", "FUT", "2026-12-30 01:00"),
        ("2026-12-30 01:15", "STK", "2026-12-30 16:30"),
        ("2026-03-09 07:30", "STK", "2026-03-09 15:30"),
        ("2026-10-28 07:30", "STK", "2026-10-28 15:30"),
        ("2026-12-26 10:00", "CASH", "2026-12-28 00:15"),
    ],
)
def test_upcoming_windows(when, sec, expected):
    now = datetime.fromisoformat(when).replace(tzinfo=RO)
    opening, key, day = next_window(SECS, now)
    assert key == sec and opening.astimezone(RO).strftime("%Y-%m-%d %H:%M") == expected
    assert clock(key, opening).session == day
    assert clock(key, opening).accepts(opening)


def test_idle_refresh_and_watchlist():
    now = datetime(2026, 12, 29, 22, 20, tzinfo=RO)
    slot = next_window(SECS, now)
    line = countdown(slot, now)
    assert "WAITING  01:55:00" in line and "FX" in line
    assert "Bucharest 2026-12-30 00:15-00:30" in line and "New York 2026-12-29 17:15-17:30" in line
    assert "01:54:50" in countdown(slot, now + timedelta(seconds=10))
    assert next_window(SECS, now, {("CASH", DAY)})[1] == "FUT"
    assert next_window(["STK"], now)[2] == DAY
    assert "SCANNING" in countdown(slot, slot[0].astimezone(UTC))
    assert next_window(["STK"], datetime(2026, 12, 24, 17, tzinfo=RO))[2] == date(2026, 12, 28)


def finish(journal, sym):
    journal.reserve(DAY, sym)
    journal.record(DAY, UNFILLED, sym)


def test_hard_cap_cross_assets_restart_and_rollover(tmp_path):
    j = Journal(tmp_path)
    for symbol in ["EURUSD", "MES", "QQQ"] + [f"TEST{i}" for i in range(46)]:
        finish(j, symbol)
    j = Journal(tmp_path)
    assert j.usage(DAY)["remaining"] == 1
    finish(j, "ZN")
    assert j.usage(DAY)["used"] == 50
    with pytest.raises(Blocked, match="50/50"):
        j.reserve(DAY, "SPY")
    j.reserve(DAY + timedelta(days=1), "EURUSD")
    assert Journal(tmp_path).usage(DAY + timedelta(days=1))["used"] == 1


def test_reduced_limit_and_reference_alias(tmp_path):
    j = Journal(tmp_path, replace(DEFAULT, attempt_limit=2))
    j.reserve(DAY, "MES", ref="unique")
    j.record(DAY, UNFILLED, "MES")
    with pytest.raises(Blocked, match="reference"):
        j.reserve(DAY, "ALIAS", ref="unique")
    finish(j, "GBPUSD")
    with pytest.raises(Blocked, match="2/2"):
        j.reserve(DAY, "MSFT")


def test_legacy_and_resume_keep_existing_slot(tmp_path):
    db = sqlite3.connect(tmp_path / "sessions.sqlite3")
    db.execute(
        "CREATE TABLE attempts (day TEXT PRIMARY KEY, symbol TEXT, status TEXT, created TEXT)"
    )
    db.execute("INSERT INTO attempts VALUES(?,?,?,?)", (str(DAY), "SPY", "reserved", "then"))
    db.commit()
    db.close()
    j = Journal(tmp_path)
    with pytest.raises(Blocked, match="Unresolved"):
        finish(j, "QQQ")
    j.resume()
    j = Journal(tmp_path)
    with pytest.raises(Blocked, match="Duplicate"):
        finish(j, "SPY")
    finish(j, "QQQ")
    assert j.usage(DAY)["used"] == 2
    assert j.snapshot()["entries"][-1]["created"] == "then"


def test_concurrent_reservations_fail_closed(tmp_path):
    journal = Journal(tmp_path)
    before = journal.check(DAY, "OTHER")
    barrier = Barrier(8)

    def attempt(index):
        j = Journal(tmp_path)
        barrier.wait(timeout=10)
        try:
            j.reserve(DAY, f"RACE{index}")
            return f"RACE{index}"
        except Blocked:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        winners = list(filter(None, pool.map(attempt, range(8))))
    assert len(winners) == 1
    journal.record(DAY, UNFILLED, winners[0])
    with pytest.raises(Blocked, match="changed exposure"):
        journal.reserve(DAY, "OTHER", version=before)
    assert journal.usage(DAY)["used"] == 1


def test_process_lease_and_halt(tmp_path):
    j = Journal(tmp_path)
    with j.exclusive():
        other = Journal(tmp_path)
        with pytest.raises(Blocked, match="runner"), other.exclusive():
            pytest.fail("Two owners")
        other.lock("manual")
        with pytest.raises(Blocked, match="lock"):
            j.reserve(DAY, "SPY")
    with other.exclusive():
        other.resume()
        finish(other, "SPY")


def test_correlated_pending_and_held_exposure():
    assert (
        exposure(DEFAULT, "QQQ", 100, 100000, [("SPY", 75), ("EURUSD", 200)], [("MES", 75)]) == 250
    )
    with pytest.raises(Blocked, match="Correlated"):
        exposure(DEFAULT, "QQQ", 100, 100000, [("SPY", 75)], [("ES", 76)])
    with pytest.raises(Blocked, match="Unknown"):
        exposure(DEFAULT, "SPY", 100, 100000, pending=[("SPY", float("nan"))])


def metal(notice=None, expiry="20270530"):
    settings = replace(DEFAULT, first_notice={"MGC:123": notice} if notice else {})
    ins = instrument("MGC", "futures", settings)
    c = ContFuture("MGC", "COMEX", currency="USD", conId=123)
    f = Future(
        "MGC", expiry, "COMEX", multiplier="10", currency="USD", conId=123, localSymbol="TEST"
    )
    ib = Mock()
    ib.reqContractDetails.return_value = [ContractDetails(contract=f, minTick=Decimal("0.1"))]
    return ib, ins, c


def test_future_first_notice_and_mapping(tmp_path):
    j = Journal(tmp_path)
    with pytest.raises(Blocked, match="Missing verified"):
        future_delivery(*metal(), DAY, j)
    assert "Missing" in j.snapshot()["mappings"][0]["status"]
    with pytest.raises(Blocked, match="35 days"):
        future_delivery(*metal(str(DAY + timedelta(days=35))), DAY, j)
    d = future_delivery(*metal(str(DAY + timedelta(days=36))), DAY, j)
    row = j.snapshot()["mappings"][0]
    assert row["series"] == row["contract"] == d.contract.conId == 123
    assert row["local"] == "TEST" and row["notice"] == str(DAY + timedelta(days=36))
    assert row["buffer"] == 35 and row["expiry"] == "20270530"


@pytest.mark.parametrize("expiry", ["202702", "20270230", "", "nonsense"])
def test_missing_or_invalid_expiry(expiry):
    with pytest.raises(Blocked):
        future_delivery(*metal("2027-01-30", expiry), DAY)


def test_conservative_last_trade_and_buffer():
    ib, ins, c = metal("2027-04-30")
    ib.reqContractDetails.return_value[0].contract.lastTradeDateOrContractMonth = "20270110"
    ib.reqContractDetails.return_value[0].realExpirationDate = "20270530"
    with pytest.raises(Blocked, match="roll guard"):
        future_delivery(ib, ins, c, DAY)
    ib, ins, c = metal("2027-02-28")
    extra = replace(ins.settings, roll_days={**ins.settings.roll_days, "MGC": 70})
    with pytest.raises(Blocked, match="70"):
        future_delivery(ib, replace(ins, settings=extra), c, DAY)
