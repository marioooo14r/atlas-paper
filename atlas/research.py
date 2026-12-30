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


@dataclass(frozen=True)
class Calibration:
    """Laplace-smoothed gross win frequency for a frozen rule and side."""

    n: int
    probability: float | None
    win_r: float | None
    loss_r: float | None
    cost_r: float | None
    margin: float
    minimum: int
    nights: float = 0

    def threshold(self, cost_r=None):
        if self.win_r is None or self.loss_r is None or self.cost_r is None:
            return None
        values = (self.win_r, self.loss_r, self.cost_r, self.margin)
        if not all(math.isfinite(v) and v >= 0 for v in values) or self.win_r <= 0:
            return None
        if cost_r is not None and (not math.isfinite(cost_r) or cost_r < 0):
            return None
        c = max(self.cost_r, cost_r or 0)
        return (self.loss_r + c) / (self.win_r + self.loss_r) + self.margin

    def veto(self, cost_r=None):
        if self.n < self.minimum:
            return f"Calibration sample {self.n} < {self.minimum} same-side test trades"
        cut = self.threshold(cost_r)
        p = self.probability
        if cut is None or p is None or not 0 < p < 1:
            return "Calibration requires both gross wins and non-wins"
        if p <= cut:
            return f"Cost gate: calibrated p(win) {p:.4f} <= required {cut:.4f} including margin"
        return ""


def calibrate(trades, asof, settings):
    # The score is formed at the close. A trade resolved at that close is observable.
    known = [t for t in trades if t.exit <= asof]
    wins = [t.gross for t in known if t.gross > 0]
    losses = [-t.gross for t in known if t.gross <= 0]
    n = len(known)
    return Calibration(
        n,
        (len(wins) + 1) / (n + 2) if n else None,
        sum(wins) / len(wins) if wins else None,
        sum(losses) / len(losses) if losses else None,
        sum(t.cost for t in known) / n if n else None,
        settings.safety_margin,
        settings.min_calibration,
        sum(t.exit - t.signal - 1 for t in known) / n if n else 0,
    )


def stability(trades, start, split, weight):
    """Fixed chronological thirds of training only, indexed by signal date."""
    blocks = [[], [], []]
    for t in trades:
        if start <= t.signal < t.exit < split:
            blocks[3 * (t.signal - start) // (split - start)].append(t.net)
    means = tuple(float(np.mean(b)) if b else 0.0 for b in blocks)
    counts = tuple(map(len, blocks))
    return counts, means, float(weight * np.std(means))


def walk_forward(trades, settings):
    """Audit the side-specific frequency forecasts on later, disjoint rule trades."""
    history = {-1: [], 1: []}
    errors = []
    for t in trades:
        bucket = history[t.side]
        c = calibrate(bucket, t.signal, settings)
        if c.n >= c.minimum and c.threshold() is not None:
            errors.append((c.probability - int(t.gross > 0)) ** 2)
        bucket.append(t)
    return len(errors), sum(errors) / len(errors) if errors else None


@dataclass
class Rule:
    name: str
    train: Stats
    test: Stats
    side: int
    same_side: Stats
    forecast: float | None
    train_ok: bool
    calibration: Calibration | None = None
    penalty: float = 0.0
    block_counts: tuple = ()
    block_ev: tuple = ()
    audit_n: int = 0
    brier: float | None = None
    train_min: int = MIN_RULE_TRAIN

    @property
    def score(self):
        return None if self.forecast is None else self.forecast - self.penalty

    def screening(self):
        if not self.side:
            return "No active signal at the completed close"
        if self.train.n < self.train_min:
            return f"Training sample {self.train.n} < {self.train_min}"
        if self.train.ev is None or self.train.ev <= 0:
            return f"Training EV {self.train.ev} must be positive"
        if not self.train_ok:
            return f"Unstable fit: thirds {self.block_counts}, {sum(x > 0 for x in self.block_ev)} positive. Need 3 trades each and 2 positive thirds"
        if self.score is None or self.score < MIN_FORECAST:
            return (
                f"Stability-adjusted forecast {self.score:.4f}R < {MIN_FORECAST:.2f}R"
                if self.score is not None
                else "Forecast unavailable"
            )
        return ""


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
    benchmark: float | None = None

    @property
    def candidate(self) -> Rule | None:
        return self.rules[self.pick] if self.pick is not None else None

    @property
    def approved(self):
        return self.candidate is not None and not self.reasons


def risk_distance(atr: float, tick: float) -> float:
    return math.ceil(STOP_ATR * atr / tick) * tick


def bar_exit(entry, risk, side, op, hi, lo):
    """Known opening gaps precede intrabar extremes. Ambiguous touches stop first."""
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
        return None
    return gross, why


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
    for j in range(signal + 1, end):
        op, hi, lo = prices[j, :3]
        hit = bar_exit(entry, risk, side, op, hi, lo)
        if hit is None:
            continue
        gross, why = hit
        return Trade(
            rule,
            side,
            signal,
            j,
            entry,
            float(entry + side * gross * risk),
            why,
            float(gross),
            float(ins.unit_cost(entry, j - signal - 1) / (risk * ins.multiplier)),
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


def predict(panel, model, split, train_stats, blocks, minimum):
    scores = np.full(panel.signals.shape, -np.inf)
    times, rules = np.nonzero(panel.signals[split:])
    times += split
    if len(times):
        scores[times, rules] = model.predict(design(panel, times, rules))
    eligible = np.array(
        [
            s.n >= minimum and s.ev > 0 and min(counts) >= 3 and sum(v > 0 for v in means) >= 2
            for s, (counts, means, _) in zip(train_stats, blocks)
        ]
    )
    penalties = np.array([p for _, _, p in blocks])
    eligible_scores = np.where(eligible, scores - penalties, -np.inf)
    best = eligible_scores.argmax(axis=1)
    best[eligible_scores.max(axis=1) < MIN_FORECAST] = -1
    return scores, best, eligible


def gates(candidate: Rule | None, policy: Stats) -> list[str]:
    reasons = []
    if candidate is None:
        reasons.append("No active rule cleared the training, stability and forecast checks")
    else:
        if warning := candidate.screening():
            reasons.append(warning)
        if candidate.test.n < MIN_RULE_TEST:
            reasons.append(f"Test sample {candidate.test.n} < {MIN_RULE_TEST}")
        elif candidate.test.stress <= 0:
            reasons.append(f"Rule EV at double costs {candidate.test.stress:.4f}R <= 0")
        if candidate.same_side.n < MIN_SIDE_TEST:
            reasons.append(f"Same-side sample {candidate.same_side.n} < {MIN_SIDE_TEST}")
        elif candidate.same_side.ev <= 0:
            reasons.append(f"Same-side net EV {candidate.same_side.ev:.4f}R <= 0")
        if candidate.calibration is None:
            reasons.append("Missing win calibration")
        elif veto := candidate.calibration.veto():
            reasons.append(veto)
    if policy.n < MIN_POLICY_TEST:
        reasons.append(f"Selector test sample {policy.n} < {MIN_POLICY_TEST}")
    elif policy.stress <= 0:
        reasons.append(f"Selector EV at double costs {policy.stress:.4f}R <= 0")
    return reasons


def research(window: Window, ins: Instrument) -> Result:
    df, start, split = window.frame, window.start, window.split
    panel = compute(df)
    prices = df[["open", "high", "low", "close"]].to_numpy(dtype=float)
    if not np.isfinite(panel.features[-1]).all() or panel.atr[-1] <= 0:
        raise Blocked("Indicators unavailable on the last completed bar")
    train, test, unresolved = [], [], 0
    by_train, by_test, blocks = [], [], []
    settings = ins.settings
    for k in range(len(NAMES)):
        always = np.full(len(df), k)
        prior, pending = path(prices, panel, ins, start, split, always)
        later, still_open = path(prices, panel, ins, split, len(df), always)
        unresolved += pending + still_open
        train.extend(prior)
        test.extend(later)
        blocks.append(stability(prior, start, split, settings.stability_weight))
        by_train.append(stats(prior))
        by_test.append(later)
    model = fit(panel, train, split)
    scores, choices, eligible = predict(panel, model, split, by_train, blocks, settings.min_train)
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
                calibrate(same, len(df) - 1, settings) if side else None,
                blocks[k][2],
                blocks[k][0],
                blocks[k][1],
                *walk_forward(by_test[k], settings),
                settings.min_train,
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
        float(prices[-1, 3] / prices[split + 1, 0] - 1),
    )
