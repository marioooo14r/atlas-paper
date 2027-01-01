"""Pure entry checks and persistent per-session reservations."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from .journal import Journal as Journal
from .markets import Blocked, Waiting
from .research import MIN_FORECAST, TARGET_R, Result, gates, risk_distance

RISK_FRACTION = 0.0025
MAX_RISK_USD = 500.0
MAX_NOTIONAL_USD = 150_000.0
PAPER_PORTS = (7497, 4002)
PAPER_ID = re.compile(r"(DUR|DU)[0-9]{4,12}")


def _account_ids(accounts: list[str]) -> list[str]:
    """Keep distinct broker IDs. Never abbreviate, alter a prefix or drop an unknown ID."""
    return list(dict.fromkeys(a.strip() if isinstance(a, str) else "" for a in accounts))


def account_guard(port: int, accounts: list[str], expected: str | None = None) -> str:
    if port not in PAPER_PORTS:
        raise Blocked("Only default TWS or Gateway paper ports are allowed")
    ids = _account_ids(accounts)
    if not ids or not all(ids):
        raise Blocked("NO-ID | Account list incomplete. Wait for TWS to finish loading and retry.")
    if len(ids) != 1:
        matched = sum(bool(PAPER_ID.fullmatch(a)) for a in ids)
        raise Blocked(
            f"MULTIPLE | {len(ids)} distinct IDs, {matched} match DU or DUR. "
            "Use a dedicated single-account paper session."
        )
    account = ids[0]
    if not PAPER_ID.fullmatch(account):
        if re.fullmatch(r"UR?[0-9]+", account):
            raise Blocked(
                "U-ID | A U or UR ID may be live. Confirm Paper Trading on the TWS login screen "
                "and check which session owns this API port."
            )
        if account.startswith("DU"):
            raise Blocked(
                "DU-FORMAT | Expected DU or DUR followed by 4 to 12 digits. Check the paper account "
                "number in TWS. Keep the ID private."
            )
        raise Blocked(
            "OTHER-ID | One ID outside the supported DU and DUR formats. Verify the paper login "
            "and its API port. Keep the ID private."
        )
    if expected is not None and expected != account:
        raise Blocked("MISMATCH | Paper account ID entered locally differs from TWS.")
    return account


def account_diagnostic(port: int, accounts: list[str]) -> str:
    """Describe order eligibility without printing account numbers or requesting balances."""
    try:
        account = account_guard(port, accounts)
    except Blocked as exc:
        return f"ORDER CHECK  LOCKED  {exc}"
    prefix = "DUR" if account.startswith("DUR") else "DU"
    return (
        f"ORDER CHECK  ID FORMAT OK ({prefix}) | One matching account format. "
        "Check the paper banner in TWS before using option 4."
    )


@dataclass(frozen=True)
class Quote:
    bid: float
    ask: float
    opening: float
    received: datetime
    feed: int
    halted: bool


@dataclass(frozen=True)
class Plan:
    action: str
    quantity: int
    limit: float
    stop: float
    target: float
    risk: float
    cost: float
    forecast_usd: float
    empirical_usd: float
    spread_bps: float


def round_tick(price: float, tick: float, up: bool) -> float:
    step = Decimal(str(tick))
    units = (Decimal(str(price)) / step).to_integral_value(
        rounding=ROUND_CEILING if up else ROUND_FLOOR
    )
    return float(units * step)


def plan(result: Result, q: Quote, nav: float, now: datetime) -> Plan:
    r = result.candidate
    ins = result.instrument
    if not result.approved or r is None or gates(r, result.policy):
        raise Blocked("Research veto")
    if not r.train_ok or r.forecast is None or r.forecast < MIN_FORECAST:
        raise Blocked("Forecast does not pass training checks")
    if result.warmup or result.start < 200:
        raise Blocked("Orders require 200 extra daily seed bars before the five-year window")
    if not all(
        math.isfinite(x) and x > 0
        for x in (
            q.ask,
            q.bid,
            q.opening,
            nav,
            result.atr,
            result.close,
            ins.tick,
            ins.multiplier,
            r.forecast,
            r.same_side.ev,
        )
    ):
        raise Blocked("Invalid price, account, model or risk value")
    if q.halted or q.feed != 1 or not -1 <= (now - q.received).total_seconds() <= 5:
        raise Blocked(
            f"Halted, stale, delayed or frozen quote (halted={q.halted}, feed={q.feed}, age={(now - q.received).total_seconds():.2f}s, require feed 1 and age -1 to 5s)"
        )
    if q.ask < q.bid:
        raise Blocked("Crossed quotes")
    spread = 10000 * (q.ask - q.bid) / q.bid
    max_spread = {"STK": 8, "CASH": 2.5, "FUT": 6}[ins.sec]
    if spread > max_spread:
        raise Waiting(f"Spread {spread:.2f} bp exceeds {max_spread} bp")
    side = r.side
    if side not in (-1, 1):
        raise Blocked("No direction")
    price = round_tick(q.ask if side == 1 else q.bid, ins.tick, side == 1)
    if abs(price - q.opening) > 0.20 * result.atr or abs(price - result.close) > 1.5 * result.atr:
        raise Waiting(
            f"Distance from open {abs(price - q.opening) / result.atr:.3f} ATR (max 0.20), from close {abs(price - result.close) / result.atr:.3f} ATR (max 1.50)"
        )
    distance = risk_distance(result.atr, ins.tick)
    if distance <= 0 or distance < 3 * ins.tick:
        raise Blocked("Stop too tight for this tick size")
    # Price is tick-aligned. Use decimal arithmetic for the exit grid too.
    unit = Decimal(str(ins.tick))
    step = side * round(distance / ins.tick) * unit
    stop, target = float(Decimal(str(price)) - step), float(Decimal(str(price)) + TARGET_R * step)
    if min(price, stop, target) <= 0:
        raise Blocked("Bracket crosses zero")
    budget = min(nav * RISK_FRACTION, MAX_RISK_USD)
    per_risk = distance * ins.multiplier
    cal = r.calibration
    nights = cal.nights
    base_cost = ins.unit_cost(price, nights)
    per_cost = ins.unit_cost(price, nights, q.ask - q.bid)
    max_units = min(
        budget / (per_risk + per_cost),
        (budget - ins.floor) / per_risk,
        min(nav, MAX_NOTIONAL_USD) / (price * ins.multiplier),
    )
    qty = math.floor(max_units / ins.step) * ins.step
    if qty < ins.minimum:
        raise Blocked(
            f"Risk budget or gross exposure cap permits {qty} units, minimum {ins.minimum}"
        )
    cost = max(qty * per_cost, ins.floor)
    risk = qty * per_risk
    if risk + cost > budget + 1e-8:
        raise Blocked("Stop and cost exceed risk budget")
    if veto := cal.veto(cost / risk):
        raise Blocked(veto)
    # Net forecasts already include historical costs. Charge only excess friction.
    extra = max(0.0, cost - qty * base_cost)
    forecast = r.forecast * risk - extra
    empirical = r.same_side.ev * risk - max(0.0, cost - cal.cost_r * risk)
    if not all(math.isfinite(x) and x > 0 for x in (forecast, empirical)):
        raise Blocked("Estimated dollar edge does not cover the current execution cost")
    return Plan(
        "BUY" if side == 1 else "SELL",
        qty,
        price,
        stop,
        target,
        risk,
        cost,
        forecast,
        empirical,
        spread,
    )
