"""Adapter tests run offline. IB objects are real, the socket and fills are mocked."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ib_async import IB, AccountValue, BarData, ContFuture, ContractDetails, Future, Stock

from atlas.broker import (
    Broker,
    Study,
    check_contract,
    flat_nav,
    future_delivery,
    get_bars,
    read_quote,
    resolve,
)
from atlas.markets import Blocked, clock, instrument
from atlas.research import Calibration, Rule, Stats
from atlas.risk import Journal, Quote, account_guard, plan

NOW = datetime(2026, 12, 29, 14, 32, tzinfo=UTC)
ACCT = "DU000001"
SPY = instrument("SPY", "etfs")
Q = Quote(99.99, 100, 100, NOW, 1, False)


def approved(sample):
    ok = Stats(n=35, ev=0.15, stress=0.1)
    return replace(
        sample,
        rules=[
            Rule("Example", ok, ok, 1, ok, 0.2, True, Calibration(35, 0.6, 2, 1, 0.04, 0.03, 8))
        ],
        pick=0,
        reasons=[],
        close=100.0,
        atr=2.0,
        policy=ok,
    )


def details():
    return ContractDetails(
        contract=Stock("SPY", "SMART", "USD", conId=999),
        timeZoneId="America/New_York",
        liquidHours="20261229:0930-20261229:1600",
        orderTypes="LMT,STP,MKT",
        minTick=Decimal("0.01"),
    )


def broker(monkeypatch):
    b = Broker(7497, ACCT)
    ib = Mock()
    api = IB()
    api.client.getReqId = iter(range(41, 63)).__next__
    ib.bracketOrder = api.bracketOrder
    ib.isConnected.return_value = True
    ib.managedAccounts.return_value = [ACCT]
    ib.reqExecutions.return_value = []
    ib.reqPositions.return_value = []
    ib.reqAllOpenOrders.return_value = []
    ib.accountValues.return_value = [
        AccountValue(ACCT, "NetLiquidation", "100000", "USD", ""),
        AccountValue(ACCT, "CashBalance", "100000", "USD", ""),
    ]
    b.ib = ib
    monkeypatch.setattr(b, "now", lambda: NOW)
    monkeypatch.setattr("atlas.broker.read_quote", lambda *a: Q)
    return b


def leg(state, qty=0, remaining=0):
    return SimpleNamespace(
        orderStatus=SimpleNamespace(status=state, filled=qty, remaining=remaining),
        log=[],
        order=object(),
        isDone=lambda: state == "Filled",
    )


@pytest.mark.parametrize(
    "port,accounts,expected",
    [
        (7496, [ACCT], ACCT),
        (4001, [ACCT], ACCT),
        (7497, [], None),
        (7497, ["U000001"], None),
        (7497, [ACCT, "U000001"], ACCT),
        (7497, [ACCT], "DU000002"),
        (7497, ["DU"], None),
        (4002, ["DEMO"], None),
    ],
)
def test_wrong_sessions(port, accounts, expected):
    with pytest.raises(Blocked):
        account_guard(port, accounts, expected)


def test_paper_ports():
    assert account_guard(7497, [ACCT]) == account_guard(4002, [ACCT], ACCT) == ACCT
    with pytest.raises(Blocked):
        Broker(7496)


@pytest.mark.parametrize("side", [1, -1])
def test_sizing_geometry_ev_and_budget(sample, side):
    r = approved(sample)
    r.candidate.side = side
    p = plan(r, Q, 100000, NOW)
    assert p.quantity > 0 and p.risk + p.cost <= 250
    assert (p.limit - p.stop) * side > 0 and (p.target - p.limit) * side > 0
    assert p.target - p.limit == pytest.approx(2 * (p.limit - p.stop))
    assert p.forecast_usd == pytest.approx(0.2 * p.risk)
    assert p.empirical_usd == pytest.approx(0.15 * p.risk)


@pytest.mark.parametrize(
    "changes",
    [
        {"feed": 2},
        {"feed": 3},
        {"feed": 4},
        {"ask": 0},
        {"bid": float("nan")},
        {"bid": 101},
        {"bid": 99},
        {"halted": True},
        {"received": NOW - timedelta(seconds=9)},
        {"opening": 92},
        {"ask": float("inf")},
    ],
)
def test_bad_quotes(sample, changes):
    with pytest.raises(Blocked):
        plan(approved(sample), replace(Q, **changes), 100000, NOW)


def test_small_account_and_warmup_refusal(sample):
    r = approved(sample)
    with pytest.raises(Blocked):
        plan(r, Q, 100, NOW)
    with pytest.raises(Blocked):
        plan(replace(r, start=199), Q, 100000, NOW)
    with pytest.raises(Blocked):
        plan(replace(r, reasons=["holdout veto"]), Q, 100000, NOW)


def test_fx_minimum_lot_and_dollars(sample):
    r = replace(approved(sample), instrument=instrument("EURUSD", "fx"), close=1.08, atr=0.006)
    q = Quote(1.07995, 1.08, 1.08, NOW, 1, False)
    p = plan(r, q, 100000, NOW)
    assert p.quantity % 1000 == 0 and p.quantity >= 25000 and p.risk + p.cost <= 250
    with pytest.raises(Blocked):
        plan(r, q, 10000, NOW)


def test_futures_multiplier_and_cap(sample):
    r = replace(approved(sample), instrument=instrument("MES", "futures"), close=6000, atr=40)
    q = Quote(6000, 6000.25, 6000, NOW, 1, False)
    p = plan(r, q, 300000, NOW)
    assert p.risk == 250 and p.quantity == 1 and p.stop == 5950.25


def test_restart_duplicate_and_crash(tmp_path):
    j = Journal(tmp_path)
    j.reserve(NOW.date(), "SPY")
    j = Journal(tmp_path)
    with pytest.raises(Blocked):
        j.reserve(NOW.date(), "AAPL")
    with pytest.raises(Blocked):
        j.check(NOW.date() + timedelta(days=1))
    j.resume()
    j.check(NOW.date() + timedelta(days=1))
    with pytest.raises(Blocked):
        j.check(NOW.date(), "SPY")
    j.lock("manual")
    with pytest.raises(Blocked):
        j.check(NOW.date() + timedelta(days=1))


def test_protective_order_support_and_market_hours():
    check_contract(details(), SPY, NOW)
    with pytest.raises(Blocked):
        check_contract(details(), SPY, NOW + timedelta(hours=7))
    with pytest.raises(Blocked):
        check_contract(replace(details(), orderTypes="LMT"), SPY, NOW)
    with pytest.raises(Blocked):
        check_contract(replace(details(), contract=ContFuture("MES")), SPY, NOW)


def test_continuous_history_dated_orders():
    ins = instrument("MES", "futures")
    c = ContFuture("MES", "CME", currency="USD", conId=790)
    f = Future("MES", "20270319", "CME", multiplier="5", currency="USD", conId=790)
    d = ContractDetails(contract=f, minTick=Decimal("0.25"))
    ib = Mock()
    ib.reqContractDetails.return_value = [d]
    match = future_delivery(ib, ins, c, NOW.date())
    assert match.contract.secType == "FUT"
    with pytest.raises(Blocked):
        future_delivery(ib, ins, c, date(2027, 3, 15))
    f.conId = 791
    with pytest.raises(Blocked):
        future_delivery(ib, ins, c, NOW.date())
    f.conId = 790
    f.multiplier = "50"
    with pytest.raises(Blocked):
        future_delivery(ib, ins, c, NOW.date())


def test_history_request_and_contract_identity():
    ib = Mock()
    ib.reqContractDetails.return_value = [details()]
    item, d = resolve(ib, SPY)
    assert item == SPY and d.contract.symbol == "SPY"
    ib.reqHistoricalData.return_value = [BarData(date=NOW.date(), open=1, high=2, low=1, close=2)]
    get_bars(ib, item, d.contract, "6 Y")
    kw = ib.reqHistoricalData.call_args.kwargs
    assert kw["useRTH"] and kw["endDateTime"] == "" and kw["durationStr"] == "6 Y"
    ib.reqContractDetails.return_value = [details(), details()]
    with pytest.raises(Blocked):
        resolve(ib, SPY)


def test_delayed_market_stream_unsubscribes():
    ib = Mock()
    ib.reqMktData.return_value.marketDataType = 3
    with pytest.raises(Blocked, match="Delayed"):
        read_quote(ib, details().contract, 100)
    ib.cancelMktData.assert_called_once()


@pytest.mark.parametrize("case", ["holding", "foreign cash", "equity", "orders"])
def test_account_conditions(case, monkeypatch):
    ib = broker(monkeypatch).ib
    if case == "holding":
        ib.reqPositions.return_value = [SimpleNamespace(position=2)]
    if case == "foreign cash":
        ib.accountValues.return_value.append(AccountValue(ACCT, "CashBalance", "234", "EUR", ""))
    if case == "equity":
        ib.accountValues.return_value = []
    if case == "orders":
        ib.reqAllOpenOrders.return_value = [object()]
    with pytest.raises(Blocked):
        flat_nav(ib, ACCT)


def test_paper_bracket_flow_and_restart(sample, tmp_path, monkeypatch):
    b = broker(monkeypatch)
    ib = b.ib
    s = Study(approved(sample), clock("STK", NOW), details(), 100)
    ib.placeOrder.side_effect = [leg("Filled", 96), leg("Submitted"), leg("PreSubmitted")]
    journal = Journal(tmp_path)
    before = Mock()
    status = b.submit(s, journal, before)
    assert "Filled" in status
    before.assert_called_once()
    calls = ib.placeOrder.call_args_list
    orders = [call.args[1] for call in calls]
    assert [o.transmit for o in orders] == [False, False, True]
    assert [o.orderType for o in orders] == ["LMT", "LMT", "STP"]
    assert [o.tif for o in orders] == ["GTD", "GTC", "GTC"]
    assert [o.action for o in orders] == ["BUY", "SELL", "SELL"]
    assert all(o.account == ACCT for o in orders)
    assert all(o.parentId == orders[0].orderId for o in orders[1:])
    assert orders[0].goodTillDate == "20261229-14:33:15"
    with pytest.raises(Blocked):
        b.submit(s, Journal(tmp_path), before)
    assert ib.placeOrder.call_count == 3


@pytest.mark.parametrize("mode", ["partial", "rejected", "lost"])
def test_uncertain_order_locks_new_entries(mode, sample, tmp_path, monkeypatch):
    b = broker(monkeypatch)
    s = Study(approved(sample), clock("STK", NOW), details(), 100)
    journal = Journal(tmp_path)
    if mode == "partial":
        b.ib.placeOrder.side_effect = [leg("Submitted", 12, 86), leg("Submitted"), leg("Submitted")]
    elif mode == "rejected":
        b.ib.placeOrder.side_effect = [leg("Submitted"), leg("Submitted"), leg("Inactive")]
    else:
        b.ib.placeOrder.side_effect = [leg("Submitted"), RuntimeError("disconnect")]
    with pytest.raises(Blocked, match="HALT"):
        b.submit(s, journal, Mock())
    assert journal.halt.exists()
    assert b.ib.cancelOrder.call_count == (0 if mode == "partial" else 1)


@pytest.mark.parametrize("reason", ["veto", "readonly", "mismatch", "order", "halt", "stale day"])
def test_no_submission_on_veto(reason, sample, tmp_path, monkeypatch):
    b = broker(monkeypatch)
    s = Study(approved(sample), clock("STK", NOW), details(), 100)
    j = Journal(tmp_path)
    if reason == "veto":
        s.result.reasons = ["rejected by holdout"]
    if reason == "readonly":
        b.expected = None
    if reason == "mismatch":
        b.ib.managedAccounts.return_value = ["U000001"]
    if reason == "order":
        b.ib.reqAllOpenOrders.return_value = [object()]
    if reason == "halt":
        j.lock("user lock")
    if reason == "stale day":
        s.session = clock("STK", NOW - timedelta(days=1))
    with pytest.raises(Blocked):
        b.submit(s, j, Mock())
    b.ib.placeOrder.assert_not_called()


def test_complete_six_year_broker_study(bars, monkeypatch):
    b = broker(monkeypatch)
    b.ib.reqContractDetails.return_value = [details()]
    historical = [
        BarData(date=x.Index.date(), open=x.open, high=x.high, low=x.low, close=x.close)
        for x in bars.itertuples()
    ]
    b.ib.reqHistoricalData.return_value = historical + [
        BarData(date=NOW.date(), open=102, high=2000, low=1, close=5)
    ]
    s = b.study(SPY)
    assert s.opening == 102 and s.result.dates[-1] == "2026-12-28"
    assert s.result.start >= 200 and len(s.result.rules) == 20
    b.ib.reqHistoricalData.return_value = historical[-1280:]
    with pytest.raises(Blocked, match="pre-window"):
        b.study(SPY)
    b.ib.placeOrder.assert_not_called()


def test_expired_parent_closes_without_fill(monkeypatch):
    from atlas.broker import monitor_parent

    ib = broker(monkeypatch).ib
    state = monitor_parent(ib, [leg("Cancelled"), leg("Cancelled"), leg("Inactive")])
    assert "without fills" in state


def test_disappearing_exit_after_acknowledgement(monkeypatch):
    from atlas.broker import monitor_parent

    ib = broker(monkeypatch).ib
    with pytest.raises(Blocked, match="without two"):
        monitor_parent(ib, [leg("Filled", 10), leg("Submitted"), leg("Cancelled")])


@pytest.mark.parametrize(
    "accounts,summary",
    [
        (["DUR000001"], "ID FORMAT OK (DUR)"),
        (["DU000001"], "ID FORMAT OK (DU)"),
        (["DUR000001", "DUR000001"], "ID FORMAT OK (DUR)"),
        (["U000001"], "LOCKED  U-ID"),
        (["UR000001"], "LOCKED  U-ID"),
        (["DU000001", "DUR000001"], "LOCKED  MULTIPLE"),
        (["DUR000001", "U000001"], "LOCKED  MULTIPLE"),
        (["DUX000001"], "LOCKED  DU-FORMAT"),
        (["OTHER000001"], "LOCKED  OTHER-ID"),
        ([], "LOCKED  NO-ID"),
    ],
)
def test_read_only_doctor_never_uses_order_access(monkeypatch, capsys, accounts, summary):
    from atlas.cli import main

    ib = Mock()
    ib.isConnected.return_value = True
    ib.managedAccounts.return_value = accounts
    ib.reqCurrentTime.side_effect = lambda: datetime.now(UTC)
    monkeypatch.setattr("atlas.broker.IB", lambda: ib)
    monkeypatch.setenv("ATLAS_PAPER_ACCOUNT", "DUR000001")
    assert main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert "CONNECTION   OK" in output and summary in output
    assert "000001" not in output
    assert ib.connect.call_args.kwargs["readonly"] is True
    ib.reqAccountUpdates.assert_not_called()
    ib.reqPositions.assert_not_called()
    ib.placeOrder.assert_not_called()
    ib.disconnect.assert_called_once()


@pytest.mark.parametrize(
    "bad",
    [
        "U000001",
        "UR000001",
        "DUR",
        "DUR12",
        "DUR000001X",
        "DURR000001",
        "DUR 000001",
        "DUR1234567890123",
        "DUR000002",
        "DU000001",
    ],
)
def test_dur_account_cannot_replace_different_id(monkeypatch, bad):
    ib = Mock()
    ib.isConnected.return_value = True
    ib.managedAccounts.return_value = [bad]
    monkeypatch.setattr("atlas.broker.IB", lambda: ib)
    with pytest.raises(Blocked):
        with Broker(7497, "DUR000001"):
            pytest.fail("A mismatched account reached paper mode")
    ib.reqAccountUpdates.assert_not_called()
    ib.placeOrder.assert_not_called()


def test_dur_entry_path_preserves_r_on_all_legs(sample, tmp_path, monkeypatch):
    b = broker(monkeypatch)
    b.expected = "DUR000001"
    ib = b.ib
    ib.managedAccounts.return_value = [b.expected]
    ib.placeOrder.side_effect = [leg("Filled", 96), leg("Submitted"), leg("PreSubmitted")]
    s = Study(approved(sample), clock("STK", NOW), details(), 100)
    with b:
        b.submit(s, Journal(tmp_path), Mock())
    ib.reqAccountUpdates.assert_called_once_with("DUR000001")
    assert [c.args[1].account for c in ib.placeOrder.call_args_list] == ["DUR000001"] * 3


def test_read_only_scan_permits_history_but_not_orders(bars, tmp_path, monkeypatch):
    b = broker(monkeypatch)
    b.expected = None
    ib = b.ib
    ib.managedAccounts.return_value = ["U000001", "DUR000001"]
    ib.reqContractDetails.return_value = [details()]
    ib.reqHistoricalData.return_value = [
        BarData(date=x.Index.date(), open=x.open, high=x.high, low=x.low, close=x.close)
        for x in bars.itertuples()
    ]
    with b:
        s = b.study(SPY)
        assert len(s.result.rules) == 20
        with pytest.raises(Blocked, match="Read-only"):
            b.submit(s, Journal(tmp_path), Mock())
    ib.reqAccountUpdates.assert_not_called()
    ib.placeOrder.assert_not_called()


def test_mask_paper_and_live_ids():
    from atlas.report import clean

    assert clean("DU000001 DUR000001 UR000001 U000001") == "[account] [account] [account] [account]"


def test_matching_dur_cli_never_removes_the_r(tmp_path, monkeypatch):
    from atlas.cli import main

    monkeypatch.setattr("atlas.cli.Journal", lambda: Journal(tmp_path))
    monkeypatch.delenv("ATLAS_PAPER_ACCOUNT", raising=False)
    monkeypatch.setattr("builtins.input", lambda _: " dur000001 ")
    run = Mock(return_value=0)
    monkeypatch.setattr("atlas.cli.run_connected", run)
    assert main(["paper", "--symbols", "SPY"]) == 0
    assert run.call_args.args[2] == "DUR000001"


def execution(ref, seq="a.b.1.01", side="BOT", qty=10, price=100.1, fee=None, account=ACCT):
    from ib_async import CommissionReport, Execution, Fill

    e = Execution(
        execId=seq,
        time=NOW,
        acctNumber=account,
        side=side,
        shares=Decimal(qty),
        price=Decimal(str(price)),
        orderRef=ref,
    )
    report = (
        CommissionReport(seq, Decimal(str(fee)), "USD") if fee is not None else CommissionReport()
    )
    return Fill(details().contract, e, report, NOW)


@pytest.mark.parametrize(
    "side,action,price,expected",
    [(1, "BOT", 100.1, 10), (1, "BOT", 99.99, -1), (-1, "SLD", 99.98, 1 / 99.99 * 100)],
)
def test_partial_delayed_fee_replay_and_correction(
    tmp_path, sample, monkeypatch, side, action, price, expected
):
    import json

    from atlas.shadow import capture, comparison

    j = Journal(tmp_path)
    b = broker(monkeypatch)
    result = approved(sample)
    result.candidate.side = side
    p = plan(result, Q, 100000, NOW)
    ref = "ATLAS-20261229-999"
    j.reserve(NOW.date(), "SPY", ref=ref, p=p, q=Q, nav=100000, signal=100)
    capture(j, result, NOW.date(), NOW, ("unconfirmed", "Partial fill", ref))
    original = execution(ref, side=action, price=price)
    b.ib.reqExecutions.return_value = [original]
    b.sync(j)
    fill = j.snapshot()["fills"][0]
    assert fill["fee"] is None
    assert fill["slippage"] == pytest.approx(expected)
    assert comparison(j.snapshot())["taken"]["pending"] == 1
    assert comparison(j.snapshot())["skipped"]["pending"] == 0
    delayed = execution(ref, side=action, price=price, fee="0.13")
    b._on_fill(None, delayed, delayed.commissionReport)
    b._on_fill(None, original)
    assert j.snapshot()["fills"][0]["fee"] == 0.13
    extra = execution(ref, "a.b.2.01", action, qty=3, price=price, fee=0)
    revised = execution(ref, "a.b.1.02", action, qty=7, price=100)
    for f in [extra, extra, revised, delayed, execution(ref, "a.b.3.01", account="DU009999")]:
        j.fill(f, ACCT)
    saved = Journal(tmp_path).snapshot()
    assert len(saved["fills"]) == 2 and sum(x["qty"] for x in saved["fills"]) == 10
    assert {x["fee"] for x in saved["fills"]} == {0, None}
    assert saved["entries"][0]["bid"] == 99.99 and saved["entries"][0]["ask"] == 100
    assert saved["entries"][0]["signal"] == 100
    assert ACCT not in json.dumps(saved)
    j.record(NOW.date(), "review required", "SPY")
    with pytest.raises(Blocked, match="Unresolved"):
        j.reserve(NOW.date(), "QQQ")
    assert j.usage(NOW.date())["used"] == 1


def study_for(sample, symbol="SPY", conid=999):
    d = details()
    d.contract.symbol = symbol
    d.contract.conId = conid
    r = replace(approved(sample), instrument=instrument(symbol, "etfs"))
    return Study(r, clock("STK", NOW), d, 100)


def test_next_entry_requires_confirmed_flat_and_matching_exit(sample, tmp_path, monkeypatch):
    b = broker(monkeypatch)
    ib = b.ib
    ib.placeOrder.side_effect = [leg("Filled", 96), leg("Submitted"), leg("PreSubmitted")] * 2
    j = Journal(tmp_path)
    b.submit(study_for(sample), j, Mock())
    ref = j.snapshot()["entries"][0]["ref"]
    second = study_for(sample, "QQQ", 1001)
    ib.reqExecutions.return_value = [execution(ref, qty=96)]
    with pytest.raises(Blocked, match="exit fills"):
        b.submit(second, j, Mock())
    ib.reqExecutions.return_value.append(execution(ref, "a.b.2.01", side="SLD", qty=96))
    ib.reqAllOpenOrders.return_value = [object()]
    with pytest.raises(Blocked, match="order already"):
        b.submit(second, j, Mock())
    ib.reqAllOpenOrders.return_value = []
    ib.reqPositions.return_value = [SimpleNamespace(position=1)]
    with pytest.raises(Blocked, match="not flat"):
        b.submit(second, j, Mock())
    ib.reqPositions.return_value = []
    assert j.usage(NOW.date())["used"] == 1
    b.submit(second, j, Mock())
    assert [r["state"] for r in j.snapshot()["entries"]] == ["open", "closed"]
    assert ib.placeOrder.call_count == 6 and j.usage(NOW.date())["used"] == 2
    assert j.snapshot()["entries"][0]["ref"] != ref
    with pytest.raises(Blocked, match="Duplicate"):
        b.submit(second, Journal(tmp_path), Mock())
    assert ib.placeOrder.call_count == 6


def test_multiple_candidates_expiry_and_restart(sample, tmp_path, monkeypatch):
    import json

    from atlas import cli
    from atlas.config import DEFAULT

    j = Journal(tmp_path)
    b = broker(monkeypatch)
    monkeypatch.setattr(cli, "Broker", lambda *a: b)
    monkeypatch.setattr(cli, "datetime", Mock(now=lambda tz: NOW))
    monkeypatch.setattr(
        "atlas.broker.monitor_parent", lambda *_: "Entry cancelled or expired without fills"
    )
    b.ib.placeOrder.side_effect = [leg("Submitted"), leg("Submitted"), leg("PreSubmitted")] * 2
    studies = [study_for(sample), study_for(sample, "QQQ", 1000)]
    b.study = Mock(side_effect=studies)
    args = SimpleNamespace(loop=True, out=tmp_path / "out", open=False, port=7497, settings=DEFAULT)
    items = [s.result.instrument for s in studies]
    cli.run_connected(args, items, ACCT, j)
    snap = j.snapshot()
    assert len(snap["entries"]) == 2 and all(r["state"] == "unfilled" for r in snap["entries"])
    paper_report = json.loads((args.out / "paper.json").read_bytes())
    assert "Net model EV" in paper_report["execution"]
    d = paper_report["dashboard"]
    assert d["groups"]["unfilled"]["pending"] == 2 and d["usage"]["remaining"] == 48
    assert "No confirmed fill" in (args.out / "paper.html").read_text(encoding="utf-8")
    cli.run_connected(args, items, ACCT, Journal(tmp_path))
    assert b.ib.placeOrder.call_count == 6 and b.study.call_count == 2


def test_cost_gate_at_actual_size_is_mandatory(sample):
    r = approved(sample)
    r.candidate.calibration = Calibration(35, 0.38, 2, 1, 0.04, 0.03, 8)
    assert plan(r, Q, 100000, NOW).empirical_usd > 0
    # Min ticket cost on a small position raises the break-even probability.
    with pytest.raises(Blocked, match="Cost gate"):
        plan(r, Q, 3000, NOW)


def test_unknown_broker_execution_blocks_without_new_reservation(sample, tmp_path, monkeypatch):
    b = broker(monkeypatch)
    b.ib.reqExecutions.return_value = [execution("ATLAS-20261229-440")]
    j = Journal(tmp_path)
    with pytest.raises(Blocked, match="Unmatched"):
        b.submit(study_for(sample), j, Mock())
    assert not j.snapshot()["entries"]
    b.ib.placeOrder.assert_not_called()


def test_cluster_cap_enforced_before_reserving(sample, tmp_path, monkeypatch):
    from atlas.config import DEFAULT

    b = broker(monkeypatch)
    j = Journal(tmp_path, replace(DEFAULT, cluster_fraction=0.001))
    with pytest.raises(Blocked, match="Correlated"):
        b.submit(study_for(sample), j, Mock())
    assert not j.snapshot()["entries"]
    b.ib.placeOrder.assert_not_called()


def test_console_late_start_never_submits(monkeypatch, tmp_path, capsys):
    from atlas import cli
    from atlas.config import DEFAULT
    from atlas.markets import universe

    start = datetime(2026, 12, 29, 20, 20, tzinfo=UTC)
    b = broker(monkeypatch)
    b.now = lambda: start
    monkeypatch.setattr(cli, "Broker", lambda *a: b)
    monkeypatch.setattr(
        cli, "datetime", Mock(now=Mock(side_effect=[start, start + timedelta(seconds=10)]))
    )
    monkeypatch.setenv("ATLAS_PAPER_ACCOUNT", ACCT)
    monkeypatch.setattr(cli.time, "sleep", Mock(side_effect=[None, KeyboardInterrupt]))
    args = SimpleNamespace(loop=True, out=tmp_path / "out", open=False, port=7497, settings=DEFAULT)
    with pytest.raises(KeyboardInterrupt):
        cli.paper_exclusive(args, universe(), Journal(tmp_path))
    msg = capsys.readouterr().out
    assert "01:55:00" in msg and "01:54:50" in msg and "00:15-00:30" in msg
    assert "0/50" in msg and "50 remaining" in msg and ACCT not in msg
    b.ib.placeOrder.assert_not_called()
    b.ib.reqHistoricalData.assert_not_called()
