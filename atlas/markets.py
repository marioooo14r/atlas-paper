"""Instrument definitions, session dates and validation of broker/CSV data."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import exchange_calendars as xc
import numpy as np
import pandas as pd

from .config import DEFAULT, Settings

RO = ZoneInfo("Europe/Bucharest")
NY = ZoneInfo("America/New_York")
FUTURES = {
    # IB symbol: exchange, dollars per point, tick, minimum calendar days left
    "MES": ("CME", 5, 0.25, 14),
    "MNQ": ("CME", 2, 0.25, 14),
    "MGC": ("COMEX", 10, 0.1, 35),
    "MCL": ("NYMEX", 100, 0.01, 10),
    "ZN": ("CBOT", 1000, 1 / 64, 35),
}
FX_MIN = {"EURUSD": 25000, "GBPUSD": 20000, "AUDUSD": 25000, "NZDUSD": 35000}
LABELS = {
    "stocks": "Stock",
    "etfs": "ETF",
    "bonds": "Bond ETF",
    "commodities": "Commodity ETF",
    "fx": "Spot FX",
    "futures": "Future",
}


class Blocked(ValueError):
    """A missing prerequisite. Never substitute a different product or made-up price."""


class Waiting(Blocked):
    """A temporary condition before reservation. Only full-session mode can keep watching."""


@dataclass(frozen=True)
class Instrument:
    symbol: str
    group: str
    sec: str = "STK"
    exchange: str = "SMART"
    multiplier: float = 1.0
    tick: float = 0.01
    min_days: int = 0
    minimum: int = 1
    step: int = 1
    settings: Settings = field(default=DEFAULT, repr=False)

    @property
    def costs(self):
        return self.settings.assets[
            "etfs" if self.group in {"bonds", "commodities"} else self.group
        ]

    @property
    def bps(self):
        return self.costs.bps

    @property
    def fixed(self):
        return self.costs.fixed(self.tick, self.multiplier)

    @property
    def floor(self):
        return self.costs.ticket_floor_usd

    @property
    def label(self) -> str:
        return LABELS[self.group]

    def unit_cost(self, price: float, nights=0, spread=0.0) -> float:
        return self.costs.unit(price, self.tick, self.multiplier, nights, spread)


def instrument(symbol: str, group: str, settings=DEFAULT) -> Instrument:
    if group == "futures" and symbol in FUTURES:
        venue, mult, tick, days = FUTURES[symbol]
        return Instrument(
            symbol,
            group,
            "FUT",
            venue,
            mult,
            tick,
            days,
            settings=settings,
        )
    if group == "fx" and symbol in FX_MIN:
        return Instrument(
            symbol,
            group,
            "CASH",
            "IDEALPRO",
            tick=0.00005,
            minimum=FX_MIN[symbol],
            step=1000,
            settings=settings,
        )
    if re.fullmatch(r"D?UR?[0-9]+", symbol):
        raise Blocked("Account-like ticker rejected")
    if group in {"stocks", "etfs", "bonds", "commodities"} and re.fullmatch(
        r"[A-Z][A-Z0-9. ]{0,8}", symbol
    ):
        return Instrument(symbol, group, settings=settings)
    raise Blocked(f"Unsupported instrument {symbol!r} in {group}")


def universe(
    path: Path | None = None, symbols: str | None = None, settings=DEFAULT
) -> list[Instrument]:
    src = path if path else Path(__file__).with_name("universe.toml")
    items = {}
    for group, names in tomllib.loads(src.read_text(encoding="utf-8-sig")).items():
        if group not in LABELS or not isinstance(names, list):
            raise Blocked(f"Unknown watchlist section or invalid list: {group}")
        for name in names:
            if name in items:
                raise Blocked(f"Duplicate ticker {name}")
            items[name] = instrument(name, group, settings)
    chosen = (
        list(dict.fromkeys(t.strip().upper() for t in symbols.split(",")))
        if symbols
        else list(items)
    )
    if not chosen or set(chosen) - items.keys():
        raise Blocked(f"Empty watchlist or unknown symbols: {sorted(set(chosen) - items.keys())}")
    return [items[x] for x in chosen]


@dataclass(frozen=True)
class Clock:
    closed: date
    session: date
    opening: datetime

    def accepts(self, now: datetime) -> bool:
        return self.opening <= now < self.opening + timedelta(minutes=15)


@lru_cache(maxsize=24)
def schedule(sec: str, day: date):
    if sec == "CASH":
        # Daily FX bars are labelled by the session end date.
        days = pd.bdate_range(day - timedelta(days=12), day + timedelta(days=12))
        return [
            (
                d.date(),
                datetime.combine(d.date() - timedelta(days=1), time(17, 15), NY),
                datetime.combine(d.date(), time(17), NY),
            )
            for d in days
            if (d.month, d.day) not in {(1, 1), (12, 25)}
        ]
    cal = xc.get_calendar("XNYS" if sec == "STK" else "CMES")
    sl = cal.schedule.loc[str(day - timedelta(days=12)) : str(day + timedelta(days=12))]
    return [
        (d.date(), r.open.to_pydatetime().astimezone(NY), r.close.to_pydatetime().astimezone(NY))
        for d, r in sl.iterrows()
    ]


def clock(sec: str, now: datetime) -> Clock:
    if now.tzinfo is None:
        raise Blocked("A timezone-aware broker clock is required")
    sessions = schedule(sec, now.astimezone(NY).date())
    # Give the historical feed a few minutes to finish updating the daily candle.
    finished = [s for s in sessions if s[2] + timedelta(minutes=5) <= now]
    if not finished or len(finished) >= len(sessions):
        raise Blocked("Session calendar unavailable")
    day, opening, _ = sessions[len(finished)]
    return Clock(finished[-1][0], day, opening)


@dataclass
class Window:
    frame: pd.DataFrame
    start: int
    split: int
    adjusted: int


def window(raw: pd.DataFrame, asof: date, sec: str) -> Window:
    """Use only the last five calendar years and up to 220 preceding seed bars."""
    if raw.empty:
        raise Blocked("Empty price history. Check market data rights in TWS.")
    df = raw.copy()
    df.columns = [str(x).lower().strip() for x in df.columns]
    if "date" in df:
        df = df.set_index("date")
    if not {"open", "high", "low", "close"}.issubset(df.columns):
        raise Blocked("Expected date, open, high, low and close")
    df.index = pd.DatetimeIndex(pd.to_datetime(df.index, errors="raise"))
    if df.index.tz is not None or df.index.hasnans or (df.index.normalize() != df.index).any():
        raise Blocked("Use daily YYYY-MM-DD session labels")
    end = pd.Timestamp(asof)
    df = df.loc[df.index <= end, ["open", "high", "low", "close"]]
    if not df.index.is_monotonic_increasing or df.index.has_duplicates:
        raise Blocked("Duplicate or unordered daily bars")
    if not len(df) or df.index[-1] != end:
        raise Blocked(f"Missing latest completed session {asof}. Stale data blocked.")
    cutoff = end - pd.DateOffset(years=5)
    split = end - pd.DateOffset(years=2)
    df = df.iloc[max(0, df.index.searchsorted(cutoff) - 220) :].astype(float).copy()
    i, j = int(df.index.searchsorted(cutoff)), int(df.index.searchsorted(split))
    if (
        len(df) - i < 1180
        or df.index[i] > cutoff + pd.Timedelta(days=6)
        or df.index.to_series().diff().max() > pd.Timedelta(days=7)
        or (df.index.weekday > 4).any()
    ):
        raise Blocked("Need five calendar years of daily sessions without material gaps")
    if sec == "STK":
        expected = xc.get_calendar("XNYS").sessions_in_range(cutoff if i else df.index[i], end)
        if not df.index[i:].equals(expected):
            raise Blocked("Missing or unexpected US equity sessions in five-year window")
    if not np.isfinite(df.values).all() or (df.values <= 0).any() or (df.high < df.low).any():
        raise Blocked("Invalid OHLC or non-positive prices")
    # Official opening or closing auctions can sit just outside filtered intraday extremes.
    hi, lo = df.max(axis=1), df.min(axis=1)
    if (((hi - df.high) + (df.low - lo)) > 0.005 * df.close).any():
        raise Blocked("OHLC conflict above 50 bp. Check the original source.")
    adjusted = int(((hi != df.high) | (lo != df.low)).sum())
    df.high, df.low = hi, lo
    if df.close.pct_change().abs().max() > 0.45:
        raise Blocked("Potential split, roll discontinuity or extreme move. Review history.")
    return Window(df, i, j, adjusted)


MARKETS = {"STK": "Stocks / ETFs", "CASH": "FX", "FUT": "Futures"}
END_BUFFER = timedelta(seconds=90)  # 75-second parent lifetime and a safety allowance


@dataclass(frozen=True)
class Period:
    sec: str
    day: date
    opening: datetime
    cutoff: datetime

    def active(self, now):
        return self.opening <= now < self.cutoff


def period(sec, now):
    """Current or next full entry period, labeled with its closing date."""
    if now.tzinfo is None or sec not in MARKETS:
        raise Blocked("Expected a time zone and known market")
    for day, opening, closing in schedule(sec, now.astimezone(NY).date()):
        cutoff = closing - END_BUFFER
        if opening < cutoff and now < cutoff:
            return Period(sec, day, opening, cutoff)
    raise Blocked(f"No session calendar available for {sec}")


def entry_deadline(sec, session, now, full_session=False):
    """The broker always derives its own deadline, independent of the runner's timers."""
    if session != clock(sec, now):
        raise Blocked("Session changed. A new daily study is required")
    if full_session:
        p = period(sec, now)
        if p.day == session.session and p.opening == session.opening and p.active(now):
            return p.cutoff
    elif session.accepts(now):
        return session.opening + timedelta(minutes=15)
    raise Blocked("Outside the current entry window")


def local_times(t):
    return f"Bucharest {t.astimezone(RO):%Y-%m-%d %H:%M:%S %Z}  |  New York {t.astimezone(NY):%Y-%m-%d %H:%M:%S %Z}"


def next_window(secs, now, seen=()):
    """Search openings, independently of the clock used to select completed bars."""
    if now.tzinfo is None:
        raise Blocked("Expected a time zone")
    local = now.astimezone(NY)
    choices = [
        (opening, sec, day)
        for sec in set(secs)
        for day, opening, _ in schedule(sec, local.date())
        if (sec, day) not in seen and now < opening + timedelta(minutes=15)
    ]
    if not choices:
        raise Blocked("No eligible window on calendar")
    return min(choices)


def countdown(slot, now):
    opening, sec, day = slot
    remaining = max(
        0,
        int((opening.astimezone(UTC) - now.astimezone(UTC)).total_seconds()),
    )
    hours, seconds = divmod(remaining, 3600)
    minutes, seconds = divmod(seconds, 60)
    action = "WAITING" if opening > now else "SCANNING"

    def span(zone):
        t = opening.astimezone(zone)
        return f"{t:%Y-%m-%d %H:%M}-{t + timedelta(minutes=15):%H:%M %Z}"

    return (
        f"{action}  {hours:02}:{minutes:02}:{seconds:02}  {MARKETS[sec]}  "
        f"Bucharest {span(RO)}  |  New York {span(NY)}  |  session {day}"
    )
