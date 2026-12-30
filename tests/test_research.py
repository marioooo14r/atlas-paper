import json
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from atlas.cli import main
from atlas.markets import NY, Blocked, clock, instrument, universe, window
from atlas.report import write_reports
from atlas.research import Calibration, Rule, Stats, Trade, fit, gates, research, simulate, stats
from atlas.strategies import NAMES, compute

END = date(2026, 12, 28)
SPY = instrument("SPY", "etfs")


def test_registry_and_watchlist():
    assert len(set(NAMES)) == 20
    assert len(universe()) == 25
    assert {i.sec for i in universe()} == {"CASH", "STK", "FUT"}
    assert universe(symbols="spy,SPY") == [SPY]
    with pytest.raises(Blocked):
        universe(symbols="UNKNOWN")
    with pytest.raises(Blocked):
        instrument("GBPJPY", "fx")


def test_no_future_changes_any_signal(bars):
    full = compute(bars)
    prior = compute(bars.iloc[:-150])
    assert np.isin(full.signals, [-1, 0, 1]).all()
    assert full.signals.shape == (len(bars), 20)
    assert np.all(np.sum(np.abs(full.signals), axis=0) > 0)
    assert np.unique(full.signals, axis=1).shape[1] == 20
    np.testing.assert_array_equal(full.signals[:-150], prior.signals)
    np.testing.assert_allclose(full.features[:-150], prior.features, equal_nan=True)
    assert not full.signals[:199].any()


def test_exclude_incomplete_and_future_bars(bars):
    past = bars.index[-12].date()
    a = window(bars, past, "STK")
    damaged = bars.copy()
    damaged.iloc[-1, :] = np.nan
    b = window(damaged, past, "STK")
    pd.testing.assert_frame_equal(a.frame, b.frame)
    assert a.frame.index[-1].date() == past and a.start == 220
    assert a.frame.index[a.start] >= pd.Timestamp(past) - pd.DateOffset(years=5)


@pytest.mark.parametrize(
    "defect",
    ["short", "gap", "duplicate", "nan", "reversed", "stale", "incoherent", "split", "one_missing"],
)
def test_bad_history_blocked(bars, defect):
    b = bars.copy()
    if defect == "short":
        b = b.iloc[-1100:]
    elif defect == "gap":
        b = b.drop(b.index[-47:-29])
    elif defect == "duplicate":
        b = pd.concat([b, b.tail(1)])
    elif defect == "nan":
        b.iloc[-100, 0] = np.nan
    elif defect == "reversed":
        b = b.iloc[::-1]
    elif defect == "stale":
        b = b.iloc[:-1]
    elif defect == "incoherent":
        b.iloc[-11, 1] = b.iloc[-11, 2] * 0.5
    elif defect == "split":
        b.iloc[-20:, :] *= 0.25
    else:
        b = b.drop(b.index[-60])
    with pytest.raises(Blocked):
        window(b, END, "STK")


def test_small_auction_difference_recorded(bars):
    b = bars.copy()
    b.iloc[-1, 3] = b.iloc[-1, 1] * 1.0001
    w = window(b, END, "STK")
    assert w.adjusted == 1 and w.frame.high.iloc[-1] == w.frame.close.iloc[-1]


def test_test_split_and_no_overlap(sample, bars):
    assert sample.start == 220 and sample.warmup == 0
    assert len(sample.rules) == 20
    assert sample.dates[sample.start] == "2021-12-28"
    assert all(sample.start <= t.signal < t.exit < sample.split for t in sample.train)
    assert all(t.signal >= sample.split for t in sample.test + sample.decisions)
    assert all(b.signal >= a.exit for a, b in zip(sample.decisions, sample.decisions[1:]))
    with pytest.raises(Blocked, match="boundary"):
        fit(compute(bars), sample.test, sample.split)


def test_holdout_mutation_cannot_change_training_or_earlier_trades(sample, bars):
    b = bars.copy()
    b.iloc[-60:, :] *= 1.04
    other = research(window(b, END, "STK"), SPY)
    assert other.train == sample.train
    cutoff = len(sample.dates) - 60
    assert [t for t in other.decisions if t.exit < cutoff] == [
        t for t in sample.decisions if t.exit < cutoff
    ]


@pytest.mark.parametrize("side", [1, -1])
def test_next_open_double_touch_stop_first(side):
    bars = np.array([[200, 300, 50], [100, 103, 97]], float)
    t = simulate(bars, np.array([0.8, 100]), SPY, 3, side, 0, 2)
    assert t.entry_price == 100 and t.exit == 1 and t.reason == "stop"
    assert t.gross == -1 and t.net < -1
    assert t.cost == pytest.approx(0.08)


@pytest.mark.parametrize("side", [1, -1])
def test_gap_loss_and_censored_trade(side):
    gap = 100 - 4 * side
    bars = np.array([[80, 91, 76], [100, 100.2, 99.8], [gap, gap + 2, gap - 2]])
    a = np.full(3, 0.8)
    assert simulate(bars, a, SPY, 0, side, 0, 2) is None
    t = simulate(bars, a, SPY, 0, side, 0, 3)
    assert t.gross == -4 and t.reason == "gap stop"


def test_ev_arithmetic_cost_stress_and_drawdown():
    trades = [Trade(0, 1, 1, 2, 100, 100, "test", x, 0.1) for x in (-1, 2, -1, 2)]
    s = stats(trades)
    assert s.ev == pytest.approx(0.4)
    assert s.ev == pytest.approx(s.win * s.avg_win + (1 - s.win) * s.avg_loss)
    assert s.stress == pytest.approx(0.3)
    assert s.drawdown == pytest.approx(1.1)
    assert stats([]).ev is None


def test_vetoes_even_with_positive_model():
    good = Stats(45, 0.2, 0.1)
    row = Rule("x", good, good, -1, good, 0.5, True, Calibration(45, 0.6, 2, 1, 0.04, 0.03, 8))
    assert not gates(row, good)
    assert gates(row, Stats(13, 0.10, 0.08))
    assert gates(row, Stats(30, 0.01, -0.01))
    row.same_side = Stats(8, -0.1, -0.2)
    assert gates(row, good)
    assert gates(None, good)


@pytest.mark.parametrize(
    "sec,when,session,closed",
    [
        ("STK", "2026-03-09T13:32:00+00:00", "2026-03-09", "2026-03-06"),
        ("STK", "2026-12-28T14:31:00+00:00", "2026-12-28", "2026-12-24"),
        ("FUT", "2026-12-27T23:03:00+00:00", "2026-12-28", "2026-12-24"),
        ("CASH", "2026-12-13T22:17:00+00:00", "2026-12-14", "2026-12-11"),
    ],
)
def test_entry_clocks(sec, when, session, closed):
    now = datetime.fromisoformat(when)
    c = clock(sec, now)
    assert str(c.session) == session and str(c.closed) == closed
    assert c.accepts(now)
    assert not c.accepts(c.opening - timedelta(seconds=1))
    assert not c.accepts(c.opening + timedelta(minutes=15))


def test_early_close_and_weekend():
    assert clock("STK", datetime(2026, 12, 24, 13, 6, tzinfo=NY)).closed == date(2026, 12, 24)
    assert not clock("STK", datetime(2026, 12, 26, 10, tzinfo=NY)).accepts(
        datetime(2026, 12, 26, 10, tzinfo=NY)
    )


def test_private_report_and_audit(tmp_path, sample):
    page = write_reports(tmp_path, [sample], {"SPY": "DU12345678 <script>"}, "test", "offline")
    html = page.read_text(encoding="utf-8")
    assert "DU12345678" not in html and "<script>" not in html and "https://" not in html
    assert html.count("<tr") == 21
    data = json.loads((tmp_path / "latest.json").read_text())
    assert len(data["instruments"][0]["rules"]) == 20
    csv = pd.read_csv(tmp_path / "trades.csv")
    assert len(csv) == len(sample.train) + len(sample.test) + len(sample.decisions)


def test_offline_cli_is_isolated(bars, tmp_path, monkeypatch):
    def no_socket(*a, **kw):
        raise AssertionError("offline mode tried to instantiate the broker")

    monkeypatch.setattr("atlas.cli.Broker", no_socket)
    bars.to_csv(tmp_path / "SPY.csv")
    args = [
        "replay",
        str(tmp_path),
        "--as-of",
        str(END),
        "--symbols",
        "SPY",
        "--out",
        str(tmp_path / "out"),
    ]
    assert main(args) == 0
    assert (tmp_path / "out" / "latest.html").exists()
