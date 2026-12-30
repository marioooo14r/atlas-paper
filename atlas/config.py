"""One validated, immutable configuration per run. All prices and fees are USD."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, fields
from datetime import date
from pathlib import Path
from types import MappingProxyType


def number(x, low, high, *, integer=False):
    if (
        type(x) not in (int, float)
        or (integer and type(x) is not int)
        or not math.isfinite(x)
        or not low <= x <= high
    ):
        raise ValueError(f"Expected a number in [{low}, {high}]")
    return x


@dataclass(frozen=True)
class Costs:
    commission_bps: float
    commission_usd: float
    ticket_floor_usd: float
    spread_bps: float
    slippage_bps: float
    slippage_ticks: float
    financing_bps_per_night: float
    roll_usd_per_night: float

    def __post_init__(self):
        for f in fields(self):
            number(getattr(self, f.name), 0, 10000)

    @property
    def bps(self):
        return self.commission_bps + self.spread_bps + self.slippage_bps

    def fixed(self, tick, multiplier):
        return self.commission_usd + self.slippage_ticks * tick * multiplier

    def unit(self, price, tick, multiplier, nights=0, spread=0.0):
        """One unit, round trip. Replace only the spread when a wider one is observed."""
        excess = max(0.0, spread - price * self.spread_bps / 10000)
        return (
            price * multiplier * (self.bps + nights * self.financing_bps_per_night) / 10000
            + self.fixed(tick, multiplier)
            + nights * self.roll_usd_per_night
            + excess * multiplier
        )


@dataclass(frozen=True)
class Settings:
    assets: dict
    attempt_limit: int
    shadow_bars: int
    min_train: int
    min_calibration: int
    stability_weight: float
    safety_margin: float
    cluster_fraction: float
    clusters: dict
    roll_days: dict
    first_notice: dict

    def __post_init__(self):
        number(self.attempt_limit, 1, 50, integer=True)
        number(self.shadow_bars, 1, 252, integer=True)
        number(self.min_train, 20, 10000, integer=True)
        number(self.min_calibration, 5, 10000, integer=True)
        number(self.stability_weight, 0.01, 10)
        number(self.safety_margin, 0, 0.99)
        number(self.cluster_fraction, 0.000001, 1)
        if set(self.assets) != {"stocks", "etfs", "fx", "futures"}:
            raise ValueError("Missing or unknown cost class")
        if set(self.roll_days) != {"MES", "MNQ", "MGC", "MCL", "ZN"}:
            raise ValueError("Expected a roll buffer for each supported future")
        for d in self.roll_days.values():
            number(d, 1, 365, integer=True)
        for key, d in self.first_notice.items():
            symbol, con_id = key.split(":")
            if (
                symbol not in self.roll_days
                or not con_id.isdigit()
                or date.fromisoformat(d).isoformat() != d
            ):
                raise ValueError("Expected SYMBOL:conId and YYYY-MM-DD for first notice")
        seen = set()
        for name, symbols in self.clusters.items():
            if (
                not name
                or not isinstance(symbols, (list, tuple))
                or not symbols
                or any(not isinstance(s, str) or not s for s in symbols)
                or seen.intersection(symbols)
            ):
                raise ValueError("Invalid or overlapping correlation groups")
            seen.update(symbols)
        if not any({"SPY", "QQQ", "MES", "ES"}.issubset(s) for s in self.clusters.values()):
            raise ValueError("Group US index exposures together")
        for name in ("assets", "clusters", "roll_days", "first_notice"):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))

    def cluster(self, symbol):
        return next((k for k, v in self.clusters.items() if symbol in v), "other")


def load(path=None):
    try:
        raw = json.loads(
            (path or Path(__file__).with_name("costs.json")).read_text(encoding="utf-8-sig")
        )
        raw["assets"] = {k: Costs(**v) for k, v in raw["assets"].items()}
        if not all(isinstance(s, list) for s in raw["clusters"].values()):
            raise ValueError("Clusters must be arrays")
        raw["clusters"] = {k: tuple(v) for k, v in raw["clusters"].items()}
        return Settings(**raw)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise ValueError(f"Invalid cost or risk configuration: {exc}") from exc


DEFAULT = load()
