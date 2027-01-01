"""The only IBKR adapter. Account and market data checks are independent of ML."""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta

import pandas as pd
from ib_async import IB, ContFuture, Contract, ContractDetails, Forex, Future, StartupFetch, Stock

from .markets import END_BUFFER, Blocked, Clock, Instrument, Waiting, clock, entry_deadline, window
from .research import Result, bar_exit, research, risk_distance
from .risk import PAPER_PORTS, Journal, Plan, Quote, account_diagnostic, account_guard, plan


@dataclass
class Study:
    result: Result
    session: Clock
    details: ContractDetails
    opening: float | None
    completed: pd.DataFrame | None = None


def resolve(ib: IB, ins: Instrument) -> tuple[Instrument, ContractDetails]:
    if ins.sec == "STK":
        request = Stock(ins.symbol, "SMART", "USD")
    elif ins.sec == "CASH":
        request = Forex(ins.symbol, exchange="IDEALPRO")
    elif ins.sec == "FUT":
        request = ContFuture(ins.symbol, ins.exchange, currency="USD")
    else:
        raise Blocked("Unsupported security")
    matches = ib.reqContractDetails(request)
    if len(matches) != 1 or not matches[0].contract:
        raise Blocked("Contract is ambiguous or unavailable")
    detail = matches[0]
    c = detail.contract
    if (c.secType, c.symbol, c.currency) != (request.secType, request.symbol, "USD") or not c.conId:
        raise Blocked("Unexpected historical contract")
    c.exchange = ins.exchange
    tick = float(detail.minTick or 0)
    if not math.isfinite(tick) or tick <= 0:
        raise Blocked("Invalid contract tick")
    # Keep a penny grid for US stocks even when IB reports sub-penny precision.
    ins = replace(ins, tick=max(ins.tick, tick)) if ins.sec != "FUT" else ins
    return ins, detail


def future_delivery(
    ib: IB, ins: Instrument, continuous: Contract, day: date, journal=None
) -> ContractDetails:
    """Match the exact front series. Never send an order on a continuous future."""
    chain = ib.reqContractDetails(Future(ins.symbol, exchange=ins.exchange, currency="USD"))
    matches = [
        d
        for d in chain
        if d.contract
        and d.contract.secType == "FUT"
        and d.contract.conId == continuous.conId
        and d.contract.symbol == ins.symbol
        and d.contract.currency == "USD"
        and d.contract.exchange == ins.exchange
    ]
    if len(matches) != 1:
        raise Blocked("Could not match the continuous series to one dated front contract")
    d = matches[0]
    c = d.contract
    expiry = d.realExpirationDate or c.lastTradeDateOrContractMonth
    notice = ins.settings.first_notice.get(f"{ins.symbol}:{c.conId}")
    days = max(ins.min_days, ins.settings.roll_days[ins.symbol])

    def log(status):
        if journal:
            journal.mapping(
                day,
                ins.symbol,
                continuous.conId,
                c.conId,
                c.localSymbol or c.symbol,
                expiry,
                notice,
                days,
                status,
            )

    def exact(value):
        if not value or len(value) != 8 or not value.isdigit():
            raise Blocked("Need an exact futures expiry")
        try:
            return datetime.strptime(value, "%Y%m%d").date()
        except ValueError as exc:
            raise Blocked("Invalid futures date") from exc

    try:
        last = exact(expiry)
        if c.lastTradeDateOrContractMonth and len(c.lastTradeDateOrContractMonth) != 6:
            last = min(last, exact(c.lastTradeDateOrContractMonth))
        if not notice and ins.symbol not in {"MES", "MNQ", "MCL"}:
            raise Blocked("Missing verified first notice date for this dated contract")
        if notice:
            first = date.fromisoformat(notice)
            if first > exact(expiry):
                raise Blocked("First notice date follows expiry")
            last = min(last, first)
        left = (last - day).days
        if left <= days:
            raise Blocked(f"Futures roll guard: {left} days to first notice or expiry <= {days}")
        if float(c.multiplier or 0) != ins.multiplier or float(d.minTick or 0) != ins.tick:
            raise Blocked("Unexpected futures tick or point value")
    except (ValueError, TypeError) as exc:
        log(str(exc))
        raise Blocked(str(exc)) from exc
    log(f"Verified until buffer before {last}")
    return d


def check_contract(detail: ContractDetails, ins: Instrument, now: datetime):
    c = detail.contract
    expected_symbol = ins.symbol[:3] if ins.sec == "CASH" else ins.symbol
    if (
        not c
        or c.secType != ins.sec
        or c.secType not in ("STK", "CASH", "FUT")
        or c.currency != "USD"
        or c.exchange != ins.exchange
        or c.symbol != expected_symbol
        or c.conId <= 0
    ):
        raise Blocked("Order contract identity mismatch")
    supported = {t.strip().upper() for t in detail.orderTypes.split(",")}
    if not {"LMT", "STP"} <= supported:
        raise Blocked("No verified limit and stop order support")
    sessions = detail.liquidSessions() if ins.sec == "STK" else detail.tradingSessions()
    ends = [s.end for s in sessions if s.start <= now < s.end]
    if not ends:
        raise Waiting("Contract is outside the broker's trading hours")
    return min(ends)


def get_bars(ib: IB, ins: Instrument, c: Contract, duration: str) -> pd.DataFrame:
    bars = ib.reqHistoricalData(
        c,
        endDateTime="",
        durationStr=duration,
        barSizeSetting="1 day",
        whatToShow="MIDPOINT" if ins.sec == "CASH" else "TRADES",
        useRTH=ins.sec == "STK",
        formatDate=1,
        timeout=50,
    )
    if not bars:
        raise Blocked("No IBKR historical bars. Check API permissions and data subscriptions.")
    return pd.DataFrame(
        [(pd.Timestamp(b.date).date(), b.open, b.high, b.low, b.close) for b in bars],
        columns=["date", "open", "high", "low", "close"],
    )


def opening_price(raw: pd.DataFrame, day: date) -> float | None:
    today = raw.loc[raw.date == day, "open"]
    return float(today.iloc[0]) if len(today) == 1 else None


def intact_setup(study: Study, raw: pd.DataFrame) -> float:
    """Use the incomplete bar only to invalidate a missed exit, never as an ML input."""
    r = study.result
    today = raw.loc[raw.date == study.session.session]
    if today.empty:
        raise Waiting("Current session opening print is unavailable")
    if len(today) != 1 or raw.date.iloc[-1] != study.session.session:
        raise Blocked("Ambiguous current session price range")
    row = today.iloc[0]
    op, hi, lo, last = (float(row[k]) for k in ("open", "high", "low", "close"))
    if not all(math.isfinite(x) and x > 0 for x in (op, hi, lo, last)) or not (
        lo <= min(op, last) <= max(op, last) <= hi
    ):
        raise Blocked("Invalid current session OHLC for delayed entry")
    if r.instrument.sec != "FUT":
        prior = raw.loc[raw.date == study.session.closed, "close"]
        if len(prior) != 1 or not math.isclose(
            float(prior.iloc[0]), r.close, abs_tol=r.instrument.tick
        ):
            raise Blocked("Prior close changed since the daily study")
        if study.opening is not None and not math.isclose(
            study.opening, op, abs_tol=r.instrument.tick
        ):
            raise Blocked("Opening print changed since the daily study")
    # Guard an exact fractional-tick touch against subtraction roundoff.
    eps = r.instrument.tick * 1e-8
    hit = bar_exit(
        op, risk_distance(r.atr, r.instrument.tick), r.candidate.side, op, hi + eps, lo - eps
    )
    if hit:
        raise Blocked(f"Daily setup expired. Modeled {hit[1]} already touched since the open")
    return op


def read_quote(ib: IB, contract: Contract, opening: float) -> Quote:
    ib.reqMarketDataType(1)
    started = datetime.now(UTC)
    ticker = ib.reqMktData(contract)
    try:
        until = time.monotonic() + 7
        while time.monotonic() < until:
            ib.sleep(0.20)
            if ticker.marketDataType in (2, 3, 4):
                raise Blocked("Delayed or frozen feed. Paper entries require streaming data.")
            if (
                ticker.marketDataType == 1
                and ticker.time
                and ticker.time >= started
                and ticker.hasBidAsk()
            ):
                attr = ticker.tickAttrib
                if attr and (attr.pastLimit or attr.preOpen):
                    raise Blocked("Quote is stale or in pre-open")
                return Quote(
                    float(ticker.bid),
                    float(ticker.ask),
                    opening,
                    ticker.time,
                    1,
                    ticker.halted in (1, 2),
                )
        raise Waiting("No fresh two-sided streaming quote with sizes")
    finally:
        ib.cancelMktData(contract)


class Occupied(Waiting):
    """Open orders or exposure prevent another parent."""


def flat_nav(ib: IB, account: str) -> float:
    if ib.reqAllOpenOrders():
        raise Occupied("An order already exists. Review the paper account in TWS.")
    if any(p.position is None or float(p.position) != 0 for p in ib.reqPositions()):
        raise Occupied("Paper account is not flat")
    values = ib.accountValues(account)
    nav = [
        v for v in values if v.tag == "NetLiquidation" and v.currency == "USD" and not v.modelCode
    ]
    if len(nav) != 1 or not math.isfinite(float(nav[0].value)) or float(nav[0].value) <= 0:
        raise Blocked("Missing USD account equity. Use a USD-base paper account.")
    cash = [v for v in values if v.tag in ("CashBalance", "TotalCashBalance")]
    if not any(v.currency == "USD" for v in cash):
        raise Blocked("Cash balances unavailable")
    for v in cash:
        if v.currency not in ("USD", "BASE") and (
            not math.isfinite(float(v.value)) or abs(float(v.value)) > 1
        ):
            raise Occupied("A foreign cash balance is already present")
    return float(nav[0].value)


def reference(day, contract):
    # There is only one daily winner per contract. The three legs share its identity.
    return f"ATLAS-{day:%Y%m%d}-{contract.conId}"


def bracket(ib: IB, contract: Contract, p: Plan, account: str, now: datetime, day: date):
    orders = ib.bracketOrder(
        p.action,
        p.quantity,
        p.limit,
        p.target,
        p.stop,
        account=account,
        orderRef=reference(day, contract),
        outsideRth=contract.secType != "STK",
    )
    orders.parent.tif = "GTD"
    orders.parent.goodTillDate = (now.astimezone(UTC) + timedelta(seconds=75)).strftime(
        "%Y%m%d-%H:%M:%S"
    )
    orders.takeProfit.tif = orders.stopLoss.tif = "GTC"
    if [o.transmit for o in orders] != [False, False, True] or not orders.parent.orderId:
        raise Blocked("Invalid attachment sequence")
    if any(o.parentId != orders.parent.orderId for o in orders[1:]):
        raise Blocked("Unlinked child order")
    return orders


def acknowledge(ib, trades) -> str:
    end = time.monotonic() + 12
    while time.monotonic() < end:
        ib.sleep(0.25)
        if not ib.isConnected():
            raise Blocked("Disconnected with submission pending")
        states = [t.orderStatus.status for t in trades]
        if any(s in {"Cancelled", "Inactive", "ApiCancelled", "PendingCancel"} for s in states):
            codes = sorted({str(e.errorCode) for t in trades for e in t.log if e.errorCode})
            raise Blocked(f"Unconfirmed bracket {states}, IBKR codes {codes}")
        if any(
            float(t.orderStatus.filled or 0) > 0 and float(t.orderStatus.remaining or 0) > 0
            for t in trades
        ):
            raise Blocked("Partial fill. Check size and protection immediately.")
        if states[0] in {"Submitted", "PreSubmitted", "Filled"} and all(
            s in {"PreSubmitted", "Submitted"} for s in states[1:]
        ):
            return " / ".join(states)
    raise Blocked("Broker did not acknowledge all three legs in time")


def monitor_parent(ib, trades):
    """Wait for a complete fill with both exits, a completed round trip, or clean expiry."""
    deadline = time.monotonic() + 85
    while time.monotonic() < deadline:
        ib.sleep(0.5)
        if not ib.isConnected():
            raise Blocked("Lost connection while checking the entry")
        parent, target, stop = [t.orderStatus for t in trades]
        if any(
            float(t.filled or 0) > 0 and float(t.remaining or 0) > 0 for t in (parent, target, stop)
        ):
            raise Blocked("Partial fill. Verify exposure and both exits in TWS.")
        if parent.status == "Filled":
            if {target.status, stop.status} == {"Filled", "Cancelled"}:
                return "Entry and one exit filled, other exit cancelled"
            if target.status in {"PreSubmitted", "Submitted"} and stop.status in {
                "PreSubmitted",
                "Submitted",
            }:
                return f"Filled / target {target.status} / stop {stop.status}"
            if target.status != "Filled" and stop.status != "Filled":
                raise Blocked("Filled entry without two acknowledged exits")
        if parent.status in {"Cancelled", "ApiCancelled"} and not parent.filled:
            if all(x.status in {"Cancelled", "ApiCancelled", "Inactive"} for x in (target, stop)):
                return "Entry cancelled or expired without fills"
        if parent.status in {"Submitted", "PreSubmitted"} and any(
            x.status in {"Cancelled", "Inactive", "ApiCancelled"} for x in (target, stop)
        ):
            raise Blocked("An exit disappeared while the parent was active")
    raise Blocked("No final entry state after the GTD deadline")


class Broker:
    def __init__(self, port: int = 7497, account: str | None = None):
        if port not in PAPER_PORTS:
            raise Blocked("Invalid paper port")
        self.port = port
        self.expected = account
        self.ib = IB()
        self._ledger = None
        self._fault = False
        self.ib.RequestTimeout = 65
        self.ib.RaiseRequestErrors = True

    def __enter__(self):
        try:
            self.ib.connect(
                "127.0.0.1",
                self.port,
                clientId=83,
                timeout=15,
                readonly=self.expected is None,
                raiseSyncErrors=True,
                fetchFields=StartupFetch(0),
            )
            self.check_connection()
            if self.expected is not None:
                self.ib.reqAccountUpdates(self.verify())
            return self
        except BaseException:
            self.ib.disconnect()
            raise

    def __exit__(self, *args):
        self.ib.disconnect()

    def check_connection(self) -> None:
        if not self.ib.isConnected():
            raise Blocked("IBKR socket disconnected")

    def diagnostic(self) -> str:
        self.check_connection()
        return account_diagnostic(self.port, self.ib.managedAccounts())

    def verify(self) -> str:
        """Only explicit paper mode may enter account-management or submission paths."""
        self.check_connection()
        if not self.expected:
            raise Blocked("Read-only mode")
        return account_guard(self.port, self.ib.managedAccounts(), self.expected)

    def now(self) -> datetime:
        now = self.ib.reqCurrentTime()
        if now.tzinfo is None or abs((now - datetime.now(UTC)).total_seconds()) > 5:
            raise Blocked("Broker clock differs from local time by over five seconds")
        return now

    def _on_fill(self, trade, fill, report=None):
        try:
            self._ledger.fill(fill, self.expected)
        except Exception:
            self._fault = True
            self._ledger.lock("Execution logging failed. Reconcile TWS before resuming.")

    def sync(self, journal):
        """Use both live callbacks and replay. Historical commissions update Fill in place."""
        account = self.verify()
        if self._ledger is None:
            self._ledger = journal
            self.ib.execDetailsEvent.connect(self._on_fill)
            self.ib.commissionReportEvent.connect(self._on_fill)
        self._ledger = journal
        fills = self.ib.reqExecutions()
        if fills:
            self.ib.sleep(0.25)
        refs = []
        for fill in fills:
            e = fill.execution
            ref = e.orderRef or ""
            if ref.startswith("ATLAS-"):
                if getattr(e, "acctNumber", None) != account:
                    raise Blocked("Execution account mismatch")
                journal.fill(fill, account)
                refs.append(ref)
        if self._fault:
            raise Blocked("Execution log unavailable. Check TWS.")
        return refs

    def _capture(self, trades, journal):
        for trade in trades:
            for fill in getattr(trade, "fills", ()):
                journal.fill(fill, self.expected)
        if self._fault:
            raise Blocked("Execution log unavailable. Check TWS.")

    def study(self, item: Instrument) -> Study:
        if self.expected is None:
            self.check_connection()
        else:
            self.verify()
        ins, details = resolve(self.ib, item)
        c = clock(ins.sec, self.now())
        raw = get_bars(self.ib, ins, details.contract, "6 Y")
        w = window(raw, c.closed, ins.sec)
        if self.expected is not None and w.start < 200:
            raise Blocked("Insufficient pre-window history for a complete five-year test")
        return Study(research(w, ins), c, details, opening_price(raw, c.session), w.frame)

    def submit(self, s: Study, journal: Journal, report, *, full_session=False) -> str:
        """One guarded order group. Never retry after beginning a submission."""
        if not self.expected:
            raise Blocked("Read-only mode")
        account = self.verify()
        r, day, d = s.result, s.session.session, s.details
        ins = r.instrument
        now = self.now()
        cutoff = entry_deadline(ins.sec, s.session, now, full_session)
        if not r.approved or r.dates[-1] != s.session.closed.isoformat():
            raise Blocked("No validated decision in the current entry window")
        version = journal.check(day, ins.symbol)
        opening = s.opening
        if full_session:
            # The daily study may be many hours old. Never reuse stale session
            # metadata or follow a changed front month with yesterday's studies.
            current, fresh = resolve(self.ib, ins)
            if fresh.contract.conId != d.contract.conId or current.tick != ins.tick:
                raise Blocked("Contract or tick changed since the daily study")
            d = fresh
        if ins.sec == "FUT":
            d = future_delivery(self.ib, ins, d.contract, day, journal)
        broker_end = check_contract(d, ins, now)
        if full_session:
            cutoff = min(cutoff, broker_end - END_BUFFER)
            if now >= cutoff:
                raise Waiting("Broker trading interval ending in 90 seconds or less")
        if ins.sec == "FUT" or full_session:
            front = get_bars(self.ib, ins, d.contract, "10 D")
        if ins.sec == "FUT":
            prior = front.loc[front.date == s.session.closed, "close"]
            if (
                len(prior) != 1
                or not math.isfinite(float(prior.iloc[0]))
                or abs(float(prior.iloc[0]) - r.close) > 0.25 * r.atr
            ):
                raise Blocked("Continuous and front prices disagree")
            opening = opening_price(front, day)
        if full_session:
            opening = intact_setup(s, front)
        if not opening:
            raise Blocked("Current session opening print is unavailable")
        refs = self.sync(journal)
        nav = flat_nav(self.ib, account)
        ref = reference(day, d.contract)
        if ref in refs:
            raise Blocked("Broker already shows the same Atlas setup")
        journal.reconcile_flat(day, refs)
        q = read_quote(self.ib, d.contract, opening)
        now = self.now()
        p = plan(r, q, nav, now)
        increment = float(d.sizeIncrement or 1)
        if (
            not math.isfinite(increment)
            or increment <= 0
            or p.quantity < float(d.minSize or 1)
            or not math.isclose(p.quantity / increment, round(p.quantity / increment), abs_tol=1e-8)
        ):
            raise Blocked("Broker minimum size or increment not met")
        orders = bracket(self.ib, d.contract, p, account, now, day)
        report(p, d.contract.localSymbol or ins.symbol)
        # Re-read global order and position state after the report is durable.
        if flat_nav(self.ib, account) < nav:
            raise Blocked("NAV changed. Refresh the study.")
        now = self.now()
        entry_deadline(ins.sec, s.session, now, full_session)
        check_contract(d, ins, now)
        if now >= cutoff:
            raise Blocked("Entry window expired before routing")
        if not -1 <= (now - q.received).total_seconds() <= 5:
            raise Waiting("Quote expired before routing")
        deadline = time.monotonic() + min(
            5 - (now - q.received).total_seconds(),
            (cutoff - now).total_seconds(),
        )
        self.verify()
        journal.reserve(
            day,
            ins.symbol,
            version=version,
            ref=ref,
            p=p,
            q=q,
            signal=r.close,
            nav=nav,
            stamp=now.isoformat(),
            deadline=deadline,
        )
        trades = []
        try:
            for order in orders:
                if time.monotonic() >= deadline:
                    raise Blocked("Quote or window expired before transmission")
                if self.verify() != order.account or journal.halt.exists():
                    raise Blocked("Paper guard changed during submission")
                trades.append(self.ib.placeOrder(d.contract, order))
            status = acknowledge(self.ib, trades)
            print(f"Bracket status  {status}. Watching entry until fill or expiry.", flush=True)
            status = monitor_parent(self.ib, trades)
            self.ib.sleep(0.25)
            self._capture(trades, journal)
            journal.record(day, status, ins.symbol)
            return status
        except BaseException as exc:
            # Do not cancel exits for a filled/partially filled parent or touch unrelated orders.
            journal.lock("Order state uncertain. Reconcile this bracket and open positions in TWS.")
            if trades and self.ib.isConnected():
                parent = trades[0]
                if not parent.isDone() and not parent.orderStatus.filled:
                    try:
                        self.ib.cancelOrder(parent.order)
                        self.ib.sleep(1)
                    except Exception:
                        logging.exception(
                            "Parent cancellation unconfirmed. Inspect TWS immediately."
                        )
            try:
                self._capture(trades, journal)
            finally:
                journal.record(day, "review required", ins.symbol)
            raise Blocked(f"HALT. Inspect all three legs and any fills in TWS now. {exc}") from exc
