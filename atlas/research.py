"""Chronological research. No network, credentials or order methods live here."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from sklearn.ensemble import ExtraTreesRegressor

from .markets import Blocked, Instrument, Window
from .strategies import NAMES, Panel, compute

STOP_ATR = 1.25
TARGET_R = 2
MIN_FIT = 250
MIN_RULE_TRAIN = 20
MIN_RULE_TEST = 10
MIN_SIDE_TEST = 5
MIN_POLICY_TEST = 20
MIN_FORECAST = 0.05


@dataclass(frozen=True)
class Trade:
    rule: int
    side: int
    signal: int
    exit: int
    entry_price: float
    exit_price: float
    reason: str
    gross: float
    cost: float

    @property
    def net(self):
        return self.gross - self.cost


@dataclass(frozen=True)
class Stats:
    n: int
    ev: float | None = None
    stress: float | None = None
    win: float | None = None
    avg_win: float | None = None
    avg_loss: float | None = None
    drawdown: float | None = None
    se: float | None = None


def stats(trades: list[Trade]) -> Stats:
    if not trades:
        return Stats(0)
    net = np.array([t.net for t in trades], dtype=float)
    costs = np.array([t.cost for t in trades])
    curve = np.r_[0.0, np.cumsum(net)]
    wins = net[net > 0]
    losses = net[net <= 0]
    return Stats(
        len(net),
        float(net.mean()),
        float((net - costs).mean()),
        float((net > 0).mean()),
        float(wins.mean()) if wins.size else 0.0,
        float(losses.mean()) if losses.size else 0.0,
        float((np.maximum.accumulate(curve) - curve).max()),
        float(net.std(ddof=1) / math.sqrt(net.size)) if net.size > 1 else None,
    )


@dataclass
class Rule:
    name: str
    train: Stats
    test: Stats
    side: int
    same_side: Stats
    forecast: float | None
    train_ok: bool


@dataclass
class Result:
    instrument: Instrument
    dates: list[str]
    start: int
    split: int
    warmup: int
    adjusted: int
    close: float
    atr: float
    rules: list[Rule]
    policy: Stats
    pick: int | None
    reasons: list[str]
    train: list[Trade]
    test: list[Trade]
    decisions: list[Trade]
    unresolved: int

    @property
    def candidate(self) -> Rule | None:
        return self.rules[self.pick] if self.pick is not None else None

    @property
    def approved(self):
        return self.candidate is not None and not self.reasons


def risk_distance(atr: float, tick: float) -> float:
    return math.ceil(STOP_ATR * atr / tick) * tick


def simulate(
    prices: np.ndarray,
    atr: np.ndarray,
    ins: Instrument,
    rule: int,
    side: int,
    signal: int,
    end: int,
) -> Trade | None:
    """One next-open entry, then GTC stop and target. 'end' is strictly exclusive."""
    if signal + 1 >= end:
        return None
    entry = float(prices[signal + 1, 0])
    risk = risk_distance(float(atr[signal]), ins.tick)
    if risk <= 0 or min(entry - side * risk, entry + side * TARGET_R * risk) <= 0:
        return None
    cost = ins.unit_cost(entry) / (risk * ins.multiplier)
    for j in range(signal + 1, end):
        op, hi, lo = prices[j, :3]
        gap = side * (op - entry)
        worse = side * ((lo if side > 0 else hi) - entry)
        better = side * ((hi if side > 0 else lo) - entry)
        if gap <= -risk:
            gross, why = gap / risk, "gap stop"
        elif gap >= TARGET_R * risk:
            gross, why = TARGET_R, "target at open"
        elif worse <= -risk:
            gross, why = -1.0, "stop"  # includes all ambiguous double touches
        elif better >= TARGET_R * risk:
            gross, why = TARGET_R, "target"
        else:
            continue
        return Trade(
            rule,
            side,
            signal,
            j,
            entry,
            float(entry + side * gross * risk),
            why,
            float(gross),
            float(cost),
        )
    # Do not train on a future exit, or turn an incomplete trade into a win.
    return None


def path(prices, panel, ins, first, end, choice):
    trades = []
    i = first
    while i < end - 1:
        rule = int(choice[i])
        if rule < 0 or not (side := int(panel.signals[i, rule])):
            i += 1
            continue
        trade = simulate(prices, panel.atr, ins, rule, side, i, end)
        if trade is None:
            return trades, 1
        trades.append(trade)
        # Today's close is observable even if the previous trade exited today.
        i = trade.exit
    return trades, 0


def design(panel: Panel, times, rules):
    direction = panel.signals[times, rules].astype(float)
    one_hot = np.eye(len(NAMES))[rules]
    return np.column_stack(
        [one_hot, direction, panel.features[times], direction[:, None] * panel.features[times, :3]]
    )


def fit(panel: Panel, trades: list[Trade], split: int) -> ExtraTreesRegressor:
    if not trades or max(t.exit for t in trades) >= split:
        raise Blocked("Invalid training boundary")
    times = np.array([t.signal for t in trades])
    if len(trades) < MIN_FIT or len(set(times)) < 100:
        raise Blocked("Too few completed trades or distinct training dates for ML")
    rules = np.array([t.rule for t in trades])
    x = design(panel, times, rules)
    y = np.array([t.net for t in trades])
    # Many correlated signals on a single date should not dominate the learner.
    weights = 1.0 / np.bincount(times)[times]
    model = ExtraTreesRegressor(
        n_estimators=96,
        min_samples_leaf=18,
        max_depth=7,
        max_features=0.8,
        n_jobs=1,
        random_state=41,
    )
    return model.fit(x, y, sample_weight=weights)


def predict(panel, model, split, train_stats):
    scores = np.full(panel.signals.shape, -np.inf)
    times, rules = np.nonzero(panel.signals[split:])
    times += split
    if len(times):
        scores[times, rules] = model.predict(design(panel, times, rules))
    eligible = np.array([s.n >= MIN_RULE_TRAIN and s.ev > 0 for s in train_stats])
    eligible_scores = np.where(eligible, scores, -np.inf)
    best = eligible_scores.argmax(axis=1)
    best[eligible_scores.max(axis=1) < MIN_FORECAST] = -1
    return scores, best, eligible


def gates(candidate: Rule | None, policy: Stats) -> list[str]:
    reasons = []
    if candidate is None:
        reasons.append("No active rule cleared training and the +0.05R forecast minimum")
    else:
        if candidate.test.n < MIN_RULE_TEST:
            reasons.append("Fewer than 10 test trades for this rule")
        elif candidate.test.stress <= 0:
            reasons.append("Rule EV is non-positive at double costs")
        if candidate.same_side.n < MIN_SIDE_TEST:
            reasons.append("Fewer than 5 test trades in this direction")
        elif candidate.same_side.ev <= 0:
            reasons.append("Non-positive test EV in this direction")
    if policy.n < MIN_POLICY_TEST:
        reasons.append("Fewer than 20 test trades for the ML selector")
    elif policy.stress <= 0:
        reasons.append("Selector EV is non-positive at double costs")
    return reasons


def research(window: Window, ins: Instrument) -> Result:
    df, start, split = window.frame, window.start, window.split
    panel = compute(df)
    prices = df[["open", "high", "low", "close"]].to_numpy(dtype=float)
    if not np.isfinite(panel.features[-1]).all() or panel.atr[-1] <= 0:
        raise Blocked("Indicators unavailable on the last completed bar")
    train, test, unresolved = [], [], 0
    by_train, by_test = [], []
    for k in range(len(NAMES)):
        always = np.full(len(df), k)
        prior, pending = path(prices, panel, ins, start, split, always)
        later, still_open = path(prices, panel, ins, split, len(df), always)
        unresolved += pending + still_open
        train.extend(prior)
        test.extend(later)
        by_train.append(stats(prior))
        by_test.append(later)
    model = fit(panel, train, split)
    scores, choices, eligible = predict(panel, model, split, by_train)
    selected, pending = path(prices, panel, ins, split, len(df), choices)
    policy = stats(selected)
    rows = []
    for k, name in enumerate(NAMES):
        side = int(panel.signals[-1, k])
        same = [t for t in by_test[k] if t.side == side]
        rows.append(
            Rule(
                name,
                by_train[k],
                stats(by_test[k]),
                side,
                stats(same),
                float(scores[-1, k]) if side else None,
                bool(eligible[k]),
            )
        )
    pick = int(choices[-1]) if choices[-1] >= 0 else None
    reasons = gates(rows[pick] if pick is not None else None, policy)
    return Result(
        ins,
        df.index.strftime("%Y-%m-%d").tolist(),
        start,
        split,
        max(0, 199 - start),
        window.adjusted,
        float(df.close.iloc[-1]),
        float(panel.atr[-1]),
        rows,
        policy,
        pick,
        reasons,
        train,
        test,
        selected,
        unresolved + pending,
    )
