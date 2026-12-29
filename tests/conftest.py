"""Deterministic fixtures for software tests only. Never used by the app."""

from datetime import date

import exchange_calendars as xc
import numpy as np
import pandas as pd
import pytest

from atlas.markets import instrument, window
from atlas.research import research

END = date(2026, 12, 28)


@pytest.fixture(scope="session")
def bars():
    dates = xc.get_calendar("XNYS").sessions_in_range("2020-12-01", END)
    rng = np.random.default_rng(413)
    n = len(dates)
    c = 100 * np.exp(np.cumsum(rng.normal(0.00015, 0.013, n)))
    o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.004, n))
    h = np.maximum(c, o) * (1 + rng.uniform(0.001, 0.013, n))
    low = np.minimum(c, o) * (1 - rng.uniform(0.001, 0.013, n))
    return pd.DataFrame(dict(open=o, high=h, low=low, close=c), index=dates.rename("date"))


@pytest.fixture(scope="session")
def sample(bars):
    return research(window(bars, END, "STK"), instrument("SPY", "etfs"))
