"""Full-session calendar, watch lifecycle and mock-only IB adapter checks."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ib_async import IB, BarData, ContFuture, ContractDetails, Forex, Future
from test_broker import ACCT, SPY, Q, broker, details, leg, study_for

from atlas import cli
from atlas.broker import Waiting
from atlas.config import DEFAULT
from atlas.journal import Journal
from atlas.markets import NY, RO, Blocked, clock, entry_deadline, instrument, period
from atlas.shadow import capture, comparison, watches

NOON = datetime(2026, 12, 29, 17, tzinfo=UTC)
DAY = NOON.date()
SEC = ("STK", "CASH", "FUT")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Only a mock transport may be used")

    monkeypatch.setattr("socket.socket.connect", forbidden)
    monkeypatch.setattr(IB, "connect", forbidden)
    monkeypatch.setattr(IB, "placeOrder", forbidden)


def args(tmp_path, loop=False):
    return SimpleNamespace(
        loop=loop, out=tmp_path / "out", open=False, port=7497, settings=DEFAULT, full_session=True
    )


def current_bars(price=100, move=1):
    return [
        BarData(date=DAY - timedelta(days=1), open=price, high=price, low=price, close=price),
        BarData(date=DAY, open=price, high=price + move, low=price - move, close=price),
    ]


def at_noon(monkeypatch):
    b = broker(monkeypatch)
    b.time = NOON
    b.now = lambda: b.time
    b.quote = Q
    b.ib.reqContractDetails.return_value = [details()]
    b.ib.reqHistoricalData.return_value = current_bars()
    b.ib.placeOrder.side_effect = [leg("Submitted"), leg("Submitted"), leg("PreSubmitted")] * 2
    monkeypatch.setattr(
        "atlas.broker.read_quote",
        lambda ib, contract, op: replace(b.quote, received=b.now(), opening=op),
    )
    monkeypatch.setattr(
        "atlas.broker.monitor_parent", lambda *_: "Entry cancelled or expired without fills"
    )
    monkeypatch.setattr(cli, "Broker", lambda *a: b)
    monkeypatch.setattr(cli, "datetime", Mock(now=lambda tz: b.now()))
    return b


def check(b, j, tmp_path, cache, items=(SPY,)):
    periods = {i.sec: period(i.sec, b.now()) for i in items}
    return cli.full_pass(b, j, args(tmp_path), items, cache, periods, b.now())


@pytest.mark.parametrize(
    "sec,local,active,cutoff",
    [
        ("STK", "2026-12-29 16:29:59", False, "2026-12-29 22:58:30"),
        ("STK", "2026-12-29 16:30:00", True, "2026-12-29 22:58:30"),
        ("STK", "2026-12-29 22:57:00", True, "2026-12-29 22:58:30"),
        ("STK", "2026-12-29 22:58:30", False, "2026-12-30 22:58:30"),
        ("STK", "2026-12-24 19:58:29", True, "2026-12-24 19:58:30"),
        ("STK", "2026-12-24 20:00:00", False, "2026-12-28 22:58:30"),
        ("STK", "2026-03-09 16:15:00", True, "2026-03-09 21:58:30"),
        ("STK", "2026-10-28 16:15:00", True, "2026-10-28 21:58:30"),
        ("CASH", "2026-12-28 00:20:00", True, "2026-12-28 23:58:30"),
        ("FUT", "2026-12-28 00:55:00", False, "2026-12-28 23:58:30"),
        ("FUT", "2026-12-28 12:30:00", True, "2026-12-28 23:58:30"),
        ("CASH", "2027-01-01 11:00:00", False, "2027-01-04 23:58:30"),
    ],
)
def test_full_session_calendar(sec, local, active, cutoff):
    now = datetime.fromisoformat(local).replace(tzinfo=RO)
    p = period(sec, now)
    assert p.active(now) is active
    assert p.cutoff.astimezone(RO).strftime("%Y-%m-%d %H:%M:%S") == cutoff
    if active:
        assert entry_deadline(sec, clock(sec, now), now, True) == p.cutoff
    else:
        with pytest.raises(Blocked):
            entry_deadline(sec, clock(sec, now), now, True)


def test_overlaps_and_market_boundaries():
    now = datetime(2026, 12, 29, 9, 29, tzinfo=NY)
    slots = {s: period(s, now) for s in SEC}
    assert [s for s, p in slots.items() if p.active(now)] == ["CASH", "FUT"]
    assert cli.next_check(slots, now, True) == now + timedelta(minutes=1)
    assert all(v.active(NOON) and v.day == DAY for v in slots.values())
    assert cli.next_check(slots, NOON, True) == NOON + timedelta(minutes=5)
    assert cli.next_check(slots, NOON, False) == slots["STK"].cutoff
    assert (
        cli.next_check(slots, slots["STK"].cutoff - timedelta(seconds=10), True)
        == slots["STK"].cutoff
    )


def test_mode_is_explicit_and_never_used_for_read_only():
    assert not cli.parser().parse_args(["paper", "--loop"]).full_session
    assert cli.parser().parse_args(["paper", "--loop", "--full-session"]).full_session
    for cmd in ("scan", "doctor", "demo", "replay", "halt", "resume"):
        with pytest.raises(SystemExit):
            cli.parser().parse_args([cmd, "--full-session"])


@pytest.mark.parametrize("side", [1, -1])
def test_midday_with_fresh_quote_only_when_enabled(monkeypatch, tmp_path, sample, side):
    b = at_noon(monkeypatch)
    s = study_for(sample)
    s.result.candidate.side = side
    j = Journal(tmp_path)
    with pytest.raises(Blocked):
        b.submit(s, j, Mock())
    assert not j.snapshot()["entries"]
    b.submit(s, j, Mock(), full_session=True)
    assert b.ib.reqHistoricalData.call_args.kwargs["durationStr"] == "10 D"
    orders = [call.args[1] for call in b.ib.placeOrder.call_args_list]
    assert len(orders) == 3 and orders[0].action == ("BUY" if side == 1 else "SELL")
    assert orders[0].goodTillDate == "20261229-17:01:15"
    assert j.usage(DAY)["used"] == 1
    with pytest.raises(Blocked, match="Duplicate"):
        b.submit(s, Journal(tmp_path), Mock(), full_session=True)
    assert b.ib.placeOrder.call_count == 3


@pytest.mark.parametrize("sec", ["CASH", "FUT"])
def test_overnight_markets_in_mid_session(monkeypatch, tmp_path, sample, sec):
    b = at_noon(monkeypatch)
    s = study_for(sample)
    if sec == "CASH":
        ins = instrument("EURUSD", "fx")
        c = Forex("EURUSD", exchange="IDEALPRO", conId=99)
        price, atr, tick = 1.08, 0.006, 0.00005
    else:
        ins = instrument("MES", "futures")
        c = Future("MES", "20270319", "CME", currency="USD", multiplier="5", conId=99)
        price, atr, tick = 6000, 30, 0.25
    d = ContractDetails(
        contract=c,
        minTick=Decimal(str(tick)),
        orderTypes="LMT,STP",
        timeZoneId="America/New_York",
        tradingHours="20261228:1800-20261229:1700",
    )
    s.result = replace(s.result, instrument=ins, close=price, atr=atr)
    s.session = clock(sec, NOON)
    s.opening = price
    s.details = d
    b.ib.reqContractDetails.return_value = [d]
    if sec == "FUT":
        s.details = ContractDetails(
            contract=ContFuture("MES", "CME", currency="USD", conId=99), minTick=Decimal(str(tick))
        )
        b.ib.reqContractDetails.side_effect = [[s.details], [d]]
    b.quote = replace(Q, ask=price, bid=price - tick)
    b.ib.reqHistoricalData.return_value = current_bars(price, atr / 2)
    j = Journal(tmp_path)
    b.submit(s, j, Mock(), full_session=True)
    assert b.ib.placeOrder.call_count == 3
    assert b.ib.placeOrder.call_args.args[0].secType == sec
    assert j.usage(DAY)["used"] == 1


@pytest.mark.parametrize(
    "side,hi,lo,reason",
    [
        (1, 105, 99, "target"),
        (1, 101, 97.5, "stop"),
        (-1, 102.5, 99, "stop"),
        (-1, 101, 95, "target"),
        (1, 105, 97.5, "stop"),
        (-1, 102.5, 95, "stop"),
        (1, float("nan"), 99, "Invalid"),
        (1, 99, 97, "Invalid"),
    ],
)
def test_missed_exit_or_bad_range_expires_setup(
    monkeypatch, tmp_path, sample, side, hi, lo, reason
):
    b = at_noon(monkeypatch)
    s = study_for(sample)
    s.result.candidate.side = side
    b.ib.reqHistoricalData.return_value[-1].high = hi
    b.ib.reqHistoricalData.return_value[-1].low = lo
    b.study = Mock(return_value=s)
    j = Journal(tmp_path)
    check(b, j, tmp_path, {})
    row = j.snapshot()["decisions"][0]
    assert row["stage"] != "watching" and reason in row["reason"]
    b.ib.reqHistoricalData.return_value = current_bars()
    check(b, Journal(tmp_path), tmp_path, {})
    assert b.study.call_count == 1 and j.usage(DAY)["used"] == 0
    b.ib.placeOrder.assert_not_called()


@pytest.mark.parametrize(
    "issue", ["price", "spread", "position", "open order", "no print", "break"]
)
def test_watch_until_ready_then_never_retry(monkeypatch, tmp_path, sample, issue):
    b = at_noon(monkeypatch)
    s = study_for(sample)
    b.study = Mock(return_value=s)
    positions = b.ib.reqPositions
    orders = b.ib.reqAllOpenOrders
    if issue == "price":
        b.quote = replace(Q, bid=100.49, ask=100.50)
    elif issue == "spread":
        b.quote = replace(Q, bid=99.5)
    elif issue == "position":
        positions.return_value = [SimpleNamespace(position=1)]
    elif issue == "open order":
        orders.return_value = [object()]
    elif issue == "no print":
        b.ib.reqHistoricalData.return_value = current_bars()[:-1]
    elif issue == "break":
        b.ib.reqContractDetails.return_value[
            0
        ].liquidHours = "20261229:0930-20261229:1159;20261229:1205-20261229:1600"
    j, cache = Journal(tmp_path), {}
    check(b, j, tmp_path, cache)
    first = j.snapshot()
    assert first["decisions"][0]["stage"] == "watching" and not first["entries"]
    assert comparison(first)["skipped"]["pending"] == 0
    b.ib.placeOrder.assert_not_called()
    b.time += timedelta(minutes=5)
    b.quote = Q
    positions.return_value = []
    orders.return_value = []
    b.ib.reqHistoricalData.return_value = current_bars()
    check(b, j, tmp_path, cache)
    check(b, Journal(tmp_path), tmp_path, {})
    saved = j.snapshot()
    assert len(saved["decisions"]) == 1 and saved["decisions"][0]["stage"] == "unfilled"
    assert j.usage(DAY)["used"] == 1 and b.ib.placeOrder.call_count == 3
    assert b.study.call_count == 1
    assert comparison(saved)["unfilled"]["pending"] == 1
    assert not watches(j, b.now())


def test_calendar_and_broker_cutoff_rechecked_before_reservation(monkeypatch, tmp_path, sample):
    b = at_noon(monkeypatch)
    j = Journal(tmp_path)
    s = study_for(sample)
    s.details.liquidHours = "20261229:0930-20261229:1202"
    b.ib.reqContractDetails.return_value = [s.details]
    b.time = NOON + timedelta(seconds=30)
    with pytest.raises(Waiting, match="90 seconds"):
        b.submit(s, j, Mock(), full_session=True)
    s.details.liquidHours = "20261229:0930-20261229:1600"
    cutoff = period("STK", NOON).cutoff.astimezone(UTC)
    b.time = cutoff - timedelta(seconds=1)
    with pytest.raises(Blocked, match="window"):
        b.submit(s, j, lambda *a: setattr(b, "time", cutoff), full_session=True)
    assert not j.snapshot()["entries"]
    b.ib.placeOrder.assert_not_called()


def test_expiry_and_crash_recovery(monkeypatch, tmp_path, sample):
    b = at_noon(monkeypatch)
    j = Journal(tmp_path)
    cutoff = period("STK", NOON).cutoff
    for symbol in ("SPY", "QQQ"):
        r = study_for(sample, symbol).result
        capture(j, r, DAY, NOON, ("watching", "Waiting for price", None), cutoff=cutoff)
    j.reserve(DAY, "SPY", ref="ATLAS-20261229-999")
    j = Journal(tmp_path)
    assert list(watches(j, NOON)) == [(DAY, "QQQ")]
    assert not watches(j, cutoff)
    rows = {r["symbol"]: r for r in j.snapshot()["decisions"]}
    assert "Waiting for price" in rows["QQQ"]["reason"] and rows["QQQ"]["stage"] == "session"
    assert rows["SPY"]["stage"] == "unconfirmed" and rows["SPY"]["ref"]
    b.study = Mock()
    check(b, j, tmp_path, {})
    b.study.assert_not_called()
    b.ib.placeOrder.assert_not_called()
    assert j.usage(DAY)["used"] == 1


def test_full_loop_starts_now_then_watches(monkeypatch, tmp_path, sample, capsys):
    b = at_noon(monkeypatch)
    b.study = Mock(return_value=study_for(sample))
    b.quote = replace(Q, bid=100.49, ask=100.50)
    j = Journal(tmp_path)
    a = args(tmp_path, True)
    targets = []

    def wait(session, journal, target):
        targets.append(target)
        assert session is b and journal is j
        if len(targets) == 1:
            assert target == NOON + timedelta(minutes=5)
            page = (a.out / "paper.html").read_text(encoding="utf-8")
            assert "1 watching" in page and "Distance from open" in page
            b.time = target
            b.quote = Q
            return
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "wait_for_check", wait)
    monkeypatch.setenv("ATLAS_PAPER_ACCOUNT", ACCT)
    with pytest.raises(KeyboardInterrupt):
        cli.paper_exclusive(a, [SPY], j)
    assert len(targets) == 2
    assert b.study.call_count == 1 and b.ib.placeOrder.call_count == 3
    payload = json.loads((a.out / "paper.json").read_bytes())
    assert payload["dashboard"]["usage"]["remaining"] == 49
    text = capsys.readouterr().out
    assert "FULL SESSION" in text and "Bucharest" in text and "New York" in text
    assert ACCT not in text and ACCT not in json.dumps(payload)


@pytest.mark.parametrize(
    "reason", ["changed", "ambiguous", "revised", "stale", "mixed", "halt", "prior"]
)
def test_full_session_blocks_bad_inputs_and_unresolved_entries(
    sample, monkeypatch, tmp_path, reason
):
    b = at_noon(monkeypatch)
    j = Journal(tmp_path)
    if reason == "changed":
        b.ib.reqContractDetails.return_value[0].contract.conId += 1
    elif reason == "ambiguous":
        b.ib.reqContractDetails.return_value = [details(), details()]
    elif reason == "revised":
        b.ib.reqHistoricalData.return_value[0].close += 0.10
    elif reason == "stale":
        monkeypatch.setattr("atlas.broker.read_quote", lambda *a: Q)
    elif reason == "mixed":
        b.ib.managedAccounts.return_value = [ACCT, "U000001"]
    elif reason == "halt":
        j.lock("offline test")
    elif reason == "prior":
        j.reserve(DAY - timedelta(days=1), "OTHER")
    with pytest.raises(Blocked):
        b.submit(study_for(sample), j, Mock(), full_session=True)
    b.ib.placeOrder.assert_not_called()
    assert j.usage(DAY)["used"] == 0


def test_restarted_watcher_cannot_switch_sides(sample, monkeypatch, tmp_path):
    b = at_noon(monkeypatch)
    first, second = study_for(sample), study_for(sample)
    second.result.candidate.side = -1
    b.study = Mock(side_effect=[first, second])
    b.ib.reqAllOpenOrders.return_value = [object()]
    check(b, Journal(tmp_path), tmp_path, {})
    b.time += timedelta(minutes=5)
    b.ib.reqAllOpenOrders.return_value = []
    check(b, Journal(tmp_path), tmp_path, {})
    rows = Journal(tmp_path).snapshot()["decisions"]
    assert len(rows) == 1 and "changed" in rows[0]["reason"] and rows[0]["stage"] != "watching"
    b.ib.placeOrder.assert_not_called()


def test_daily_veto_is_terminal_and_legacy_attempts_survive(sample, monkeypatch, tmp_path):
    b = at_noon(monkeypatch)
    veto = study_for(sample)
    veto.result.candidate.calibration = replace(veto.result.candidate.calibration, probability=0.1)
    veto.result.reasons = ["Cost gate"]
    b.study = Mock(return_value=veto)
    j = Journal(tmp_path)
    j.reserve(DAY, "QQQ")
    j.record(DAY, "Entry cancelled or expired without fills", "QQQ")
    items = (SPY, instrument("QQQ", "etfs"))
    check(b, j, tmp_path, {}, items)
    check(b, Journal(tmp_path), tmp_path, {}, items)
    assert b.study.call_count == 1 and j.usage(DAY)["used"] == 1
    assert j.snapshot()["decisions"][0]["stage"] == "cost"
    b.ib.placeOrder.assert_not_called()


def test_two_separate_candidates_share_a_lower_session_cap(sample, monkeypatch, tmp_path):
    b = at_noon(monkeypatch)
    j = Journal(tmp_path, replace(DEFAULT, attempt_limit=1))
    items = (SPY, instrument("QQQ", "etfs"))
    b.study = Mock(side_effect=[study_for(sample), study_for(sample, "QQQ", 1000)])
    check(b, j, tmp_path, {}, items)
    assert j.usage(DAY)["remaining"] == 0 and b.ib.placeOrder.call_count == 3
    rows = {r["symbol"]: r for r in j.snapshot()["decisions"]}
    assert "1/1" in rows["QQQ"]["reason"] and rows["QQQ"]["stage"] == "session"
    assert rows["SPY"]["stage"] == "unfilled"


def test_full_session_partial_fill_halts_even_on_restart(sample, monkeypatch, tmp_path):
    b = at_noon(monkeypatch)
    b.ib.placeOrder.side_effect = [leg("Submitted", 12, 84), leg("Submitted"), leg("PreSubmitted")]
    b.study = Mock(return_value=study_for(sample))
    j = Journal(tmp_path)
    check(b, j, tmp_path, {})
    assert j.halt.exists() and j.usage(DAY)["used"] == 1
    assert j.snapshot()["decisions"][0]["stage"] == "unconfirmed"
    with pytest.raises(Blocked, match="Halt"):
        check(b, Journal(tmp_path), tmp_path, {})
    assert b.ib.placeOrder.call_count == 3


def test_wait_yields_to_callbacks_and_stops_on_halt(monkeypatch, tmp_path):
    b = at_noon(monkeypatch)
    j = Journal(tmp_path)
    b.ib.sleep.side_effect = lambda seconds: j.lock("manual halt")
    with pytest.raises(Blocked, match="lock"):
        cli.wait_for_check(b, j, NOON + timedelta(minutes=5))
    b.ib.sleep.assert_called_once_with(10)
    b.ib.placeOrder.assert_not_called()


def test_full_loop_stays_idle_on_weekend(monkeypatch, tmp_path, capsys):
    b = at_noon(monkeypatch)
    b.time = datetime(2026, 12, 26, 12, tzinfo=UTC)
    b.study = Mock()
    j = Journal(tmp_path)
    monkeypatch.setenv("ATLAS_PAPER_ACCOUNT", ACCT)
    wait = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(cli, "wait_for_check", wait)
    with pytest.raises(KeyboardInterrupt):
        cli.paper_exclusive(args(tmp_path, True), [SPY], j)
    assert wait.call_args.args[-1].astimezone(RO).isoformat() == "2026-12-28T16:30:00+02:00"
    assert "WAITING until" in capsys.readouterr().out
    b.study.assert_not_called()
    b.ib.placeOrder.assert_not_called()
    assert not j.snapshot()["entries"]


def test_full_day_keeps_one_watch_until_final_five_minute_check(monkeypatch, tmp_path, sample):
    b = at_noon(monkeypatch)
    b.study = Mock(return_value=study_for(sample))
    journal, cache = Journal(tmp_path), {}
    p = period("STK", NOON)
    b.time = p.opening.astimezone(UTC)
    b.quote = replace(Q, bid=100.49, ask=100.50)
    for _ in range(77):
        check(b, journal, tmp_path, cache)
        b.time = cli.next_check({"STK": p}, b.time, True)
    b.ib.placeOrder.assert_not_called()
    assert b.time.astimezone(NY).strftime("%H:%M") == "15:55"
    assert journal.usage(DAY)["used"] == 0
    assert len(journal.snapshot()["decisions"]) == 1
    b.quote = Q
    check(b, journal, tmp_path, cache)
    assert journal.usage(DAY)["used"] == 1
    assert b.ib.placeOrder.call_count == 3 and b.study.call_count == 1
    assert b.ib.reqHistoricalData.call_count == 78
    assert len(journal.snapshot()["decisions"]) == 1
    assert not watches(journal, p.cutoff)


def test_read_only_expiry_does_not_finalize_a_pending_order(monkeypatch, tmp_path, sample):
    j = Journal(tmp_path)
    p = period("STK", NOON)
    for symbol in ("SPY", "QQQ"):
        r = study_for(sample, symbol).result
        capture(j, r, DAY, NOON, ("watching", "Waiting for price", None), cutoff=p.cutoff)
    j.reserve(DAY, "SPY", ref="ATLAS-20261229-999")
    watches(j, p.cutoff, recover=False)
    rows = {r["symbol"]: r["stage"] for r in j.snapshot()["decisions"]}
    assert rows == {"QQQ": "session", "SPY": "watching"}
    assert j.snapshot()["entries"][0]["state"] == "reserved"
