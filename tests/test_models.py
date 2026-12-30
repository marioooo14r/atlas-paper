"""Chronological model, costs and shadow outcomes. All data are synthetic."""

import json
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from atlas import cli
from atlas.broker import Study
from atlas.config import DEFAULT, load
from atlas.dashboard import snapshot
from atlas.journal import Journal
from atlas.markets import clock, instrument
from atlas.report import write_reports
from atlas.research import (
    Calibration,
    Rule,
    Stats,
    Trade,
    calibrate,
    gates,
    predict,
    simulate,
    stability,
    walk_forward,
)
from atlas.shadow import advance, capture, decided, outcome, rows_for, stage_for
from atlas.strategies import Panel

DAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 14, 32, tzinfo=UTC)
SPY = instrument("SPY", "etfs")


@pytest.mark.parametrize(
    "sym,group,price,base,night",
    [
        ("AAPL", "stocks", 100, 0.10, 0.003),
        ("SPY", "etfs", 100, 0.08, 0.003),
        ("TLT", "bonds", 100, 0.08, 0.003),
        ("EURUSD", "fx", 1, 0.0003, 0.00005),
        ("MES", "futures", 6000, 10.5, 0.1),
    ],
)
def test_round_trip_config(sym, group, price, base, night):
    ins = instrument(sym, group)
    assert ins.unit_cost(price) == pytest.approx(base)
    assert ins.unit_cost(price, 2) == pytest.approx(base + 2 * night)
    wider = price * ins.costs.spread_bps / 10000 + ins.tick
    assert ins.unit_cost(price, 0, wider) == pytest.approx(base + ins.tick * ins.multiplier)


def test_holding_cost_in_simulation():
    bars = np.array([[100, 100, 100], [100, 100, 100], [100, 100, 99]])
    t = simulate(bars, np.full(3, 0.8), SPY, 0, 1, 0, 3)
    assert t.cost == pytest.approx(0.083)
    assert t.net == pytest.approx(-1.083)


def test_custom_json_and_validation(tmp_path):
    p = tmp_path / "costs.json"
    p.write_bytes(cli.Path(cli.__file__).with_name("costs.json").read_bytes())
    raw = json.loads(p.read_bytes())
    raw["assets"]["etfs"]["commission_bps"] = 4
    raw["attempt_limit"] = 7
    p.write_text(json.dumps(raw))
    s = load(p)
    assert s.attempt_limit == 7 and instrument("SPY", "etfs", s).unit_cost(100) == pytest.approx(
        0.1
    )
    raw["assets"]["fx"]["commission_bps"] = float("nan")
    p.write_text(json.dumps(raw))
    with pytest.raises(ValueError):
        load(p)


@pytest.mark.parametrize(
    "field,bad",
    [
        ("attempt_limit", 0),
        ("attempt_limit", 51),
        ("attempt_limit", True),
        ("attempt_limit", 2.5),
        ("min_train", 19),
        ("min_calibration", 2),
        ("shadow_bars", 0),
        ("safety_margin", -0.1),
        ("stability_weight", 0),
        ("cluster_fraction", float("inf")),
    ],
)
def test_config_fails_closed(field, bad):
    with pytest.raises(ValueError):
        replace(DEFAULT, **{field: bad})


def trades():
    return [Trade(0, 1, i, i + 1, 100, 100, "test", 2 if i % 2 else -1, 0.1) for i in range(12)]


def test_gross_calibration_strict_margin_and_no_future_labels():
    c = calibrate(trades(), 8, DEFAULT)
    assert c.n == 8 and c.probability == 0.5 and c.win_r == 2 and c.loss_r == 1
    assert c.threshold() == pytest.approx(1.1 / 3 + 0.03) and not c.veto()
    assert c.threshold(0.05) == c.threshold()
    assert c.threshold(0.2) == pytest.approx(1.2 / 3 + 0.03)
    assert replace(c, probability=c.threshold()).veto()
    assert c.veto(0.6)
    assert replace(c, n=7).veto()
    assert replace(c, win_r=None).veto()
    assert calibrate(trades() + [replace(trades()[0], exit=99, gross=50)], 8, DEFAULT) == c
    count, err = walk_forward(trades(), DEFAULT)
    assert count == 4 and err == pytest.approx((0.25 + (6 / 11) ** 2 + 0.25 + (7 / 13) ** 2) / 4)


def test_reject_one_lucky_regime_and_under_sampled_rule():
    prior = trades() * 2
    blocks = stability(prior, 0, 36, 0.2)
    assert blocks[0] == (24, 0, 0) and blocks[2] > 0
    assert stability(prior + [replace(prior[0], exit=36, gross=100)], 0, 36, 0.2) == blocks
    panel = Panel(np.ones((4, 5), dtype=int), np.zeros((4, 4)), np.ones(4))

    class Model:
        @staticmethod
        def predict(x):
            return np.tile([5, 4, 3, 0.32, 0.28], len(x) // 5)

    stats = [Stats(24, 0.5)] * 5
    stats[1] = Stats(19, 1)
    good = ((10, 10, 10), (0.1, 0.2, 0.3), 0.015)
    fit = [blocks, good, ((10, 10, 10), (-1, -1, 6), 0.5), ((10, 10, 10), (0.1, 0.3, 1), 0.1), good]
    _, choices, eligible = predict(panel, Model(), 2, stats, fit, 20)
    assert list(eligible) == [False, False, False, True, True]
    assert list(choices) == [-1, -1, 4, 4]


def strong_result(sample):
    stats = Stats(30, 0.15, 0.08)
    row = Rule(
        "Example", stats, stats, 1, stats, 0.20, True, Calibration(30, 0.6, 2, 1, 0.04, 0.03, 8)
    )
    return replace(sample, rules=[row], pick=0, reasons=[], close=100, atr=0.8, policy=stats)


def frame():
    return pd.DataFrame(
        [[100, 103, 98, 101], [100, 100.2, 99.8, 100.1], [100, 100.7, 99.7, 100.6]],
        columns=["open", "high", "low", "close"],
        index=pd.to_datetime(["2026-12-29", "2026-12-30", "2026-12-31"]),
    )


def test_shadow_skips_decision_bar_dedups_and_freezes(sample, tmp_path):
    result = strong_result(sample)
    result.instrument = replace(SPY, settings=replace(DEFAULT, shadow_bars=2))
    j = Journal(tmp_path)
    for _ in range(2):
        capture(j, result, DAY, NOW, ("risk", "risk exceeds cap", None))
    assert decided(j, DAY, "SPY")
    df = frame()
    stamp = datetime(2026, 12, 31, 16, tzinfo=UTC)
    study = Study(result, clock("STK", stamp), None, None, df)
    advance(j, study, stamp)
    assert j.snapshot()["decisions"][0]["outcome"] is None
    stamp += timedelta(hours=7)
    study.session = clock("STK", stamp)
    advance(j, study, stamp)
    rows = Journal(tmp_path).snapshot()["decisions"]
    assert len(rows) == 1 and rows[0]["outcome"] == pytest.approx(0.6 - 0.083)
    assert rows[0]["through"] == "2026-12-31" and rows[0]["resolution"] == "horizon close"
    df.iloc[-1, 2] = 90
    advance(j, study, stamp)
    assert j.snapshot()["decisions"] == rows
    assert j.usage(DAY)["used"] == 0


@pytest.mark.parametrize("side", [-1, 1])
def test_shadow_no_gap_skip_and_stop_first(side):
    model = dict(
        first=str(DAY),
        sec="STK",
        cost=asdict(SPY.costs),
        risk=1,
        side=side,
        horizon=3,
        tick=0.01,
        multiplier=1,
    )
    assert outcome(model, frame().iloc[1:]) is None
    assert outcome(model, frame()) == (-1.08, str(DAY), "stop")


def test_dashboard_reasons_and_history_survive_scan(sample, tmp_path):
    r = strong_result(sample)
    original = r.candidate
    r.rules += [
        replace(original, name="runner up", forecast=0.1),
        replace(original, name="weak", train=Stats(3, 0.6)),
        replace(
            original, name="expensive", calibration=replace(original.calibration, probability=0.2)
        ),
    ]
    rows = rows_for(r, DAY, NOW)
    assert [row["stage"] for row in rows] == ["read-only", "competition", "strategy", "cost"]
    assert "3 < 20" in rows[2]["reason"] and "0.2000 <=" in rows[3]["reason"]
    assert (
        rows_for(replace(r, rules=[replace(original, side=0)], pick=None), DAY, NOW)[0]["stage"]
        == "no signal"
    )
    assert gates(replace(original, calibration=None), r.policy)
    journal = Journal(tmp_path)
    capture(journal, r, DAY, NOW, ("risk", "<test> DUR123456", None))
    out = tmp_path / "out"
    write_reports(out, [r], {}, "test", "paper", snapshot(journal, DAY, "Paper scan complete"))
    saved = (out / "paper.json").read_bytes()
    write_reports(
        out, [], {}, "test", "scan", snapshot(journal, DAY, "Read-only scan complete", rows)
    )
    assert (out / "paper.json").read_bytes() == saved
    html = (out / "latest.html").read_text(encoding="utf-8")
    assert "&lt;test&gt;" in html and "DUR123456" not in html and "No order sent" in html
    assert "Paper decision history" in html and "Current scan" in html
    assert snapshot(journal, DAY, "x")["groups"]["skipped"]["pending"] == 4


@pytest.mark.parametrize(
    "reason,stage",
    [
        ("No fresh two-sided streaming quote with sizes", "data / broker"),
        ("Missing verified first notice date", "roll"),
        ("Session cap reached: 2/2", "session"),
        ("Halted, stale, delayed or frozen quote", "data / broker"),
        ("Risk budget", "risk"),
        ("Spread exceeds 8bp", "cost"),
        ("HALT. Inspect all three legs", "unconfirmed"),
    ],
)
def test_stage(reason, stage):
    assert stage_for(reason) == stage


def test_demo_offline(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected network/browser")

    monkeypatch.setattr(cli, "Broker", forbidden)
    monkeypatch.setattr("socket.socket.connect", forbidden)
    monkeypatch.setattr(cli.webbrowser, "open", forbidden)
    monkeypatch.setenv("ATLAS_PAPER_ACCOUNT", "DUR000001")
    assert cli.main(["--demo", "--no-open", "--out", str(tmp_path)]) == 0
    raw = (tmp_path / "latest.json").read_text()
    d = json.loads(raw)
    assert "DUR000001" not in raw and not d["dashboard"]["entries"]
    assert d["dashboard"]["groups"]["skipped"]["resolved"] > 0
    assert len(d["instruments"][0]["rules"]) == 20 and d["instruments"][0]["bars"] > 1200
