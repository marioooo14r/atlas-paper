"""Twenty fixed, causal daily rules shared by research and the paper runner."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

NAMES = (
    "SMA trend",
    "EMA impulse",
    "MACD momentum",
    "Donchian breakout",
    "63-day momentum",
    "ADX direction",
    "Ichimoku lines",
    "Keltner expansion",
    "Bollinger fade",
    "RSI pullback",
    "Stochastic reversal",
    "CCI extremes",
    "Three down or up",
    "Failed 10-day break",
    "Inside range break",
    "Low-volatility release",
    "Moving-average retest",
    "Elder ray recovery",
    "Strong close",
    "Gap exhaustion",
)


@dataclass
class Panel:
    signals: np.ndarray
    features: np.ndarray
    atr: np.ndarray


def rsi(c, n):
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return (100 * gain / (gain + loss)).fillna(50)


def compute(df: pd.DataFrame) -> Panel:
    o, h, low, c = df.open, df.high, df.low, df.close
    prev = c.shift(1)
    true_range = pd.concat([h - low, (h - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    atr = true_range.ewm(alpha=1 / 14, adjust=False).mean()
    scale = atr.replace(0, np.nan)

    def ema(n):
        return c.ewm(span=n, adjust=False).mean()

    def mid(n):
        return (h.rolling(n).max() + low.rolling(n).min()) / 2

    def side(bull, bear):
        return np.select([bull & ~bear, bear & ~bull], [1, -1], default=0)

    e8, e20, e35 = ema(8), ema(20), ema(35)
    s20, s50, s200 = (c.rolling(n).mean() for n in (20, 50, 200))
    momentum = c.pct_change(63)
    macd = ema(12) - ema(26)
    trigger = macd.ewm(span=9, adjust=False).mean()
    up, down = h.diff(), -low.diff()
    plus = up.where((up > down) & (up > 0), 0).ewm(alpha=1 / 14, adjust=False).mean()
    minus = down.where((down > up) & (down > 0), 0).ewm(alpha=1 / 14, adjust=False).mean()
    dx = (plus - minus).abs() / (plus + minus).replace(0, np.nan)
    adx = 100 * dx.ewm(alpha=1 / 14, adjust=False).mean()
    tenkan, kijun = mid(9), mid(26)
    z = (c - s20) / c.rolling(20).std(ddof=0).replace(0, np.nan)
    r2, r14 = rsi(c, 2), rsi(c, 14)
    high14, low14 = h.rolling(14).max(), low.rolling(14).min()
    k = (c - low14) / (high14 - low14).replace(0, np.nan)
    d = k.rolling(3).mean()
    typical = (h + low + c) / 3
    mad = typical.rolling(20).apply(lambda x: np.mean(np.abs(x - x.mean())), raw=True)
    cci = (typical - typical.rolling(20).mean()) / (0.015 * mad.replace(0, np.nan))
    change3 = np.sign(c.diff()).rolling(3).sum()
    prior_low = low.rolling(10).min().shift(1)
    prior_high = h.rolling(10).max().shift(1)
    inside = (h.shift(1) < h.shift(2)) & (low.shift(1) > low.shift(2))
    ret = c.pct_change()
    v10, v60 = ret.rolling(10).std(), ret.rolling(60).std()
    quiet = v10.shift(1) < 0.8 * v60.shift(1)
    bear, bull = low - ema(13), h - ema(13)
    close_in_range = (c - low) / (h - low).replace(0, np.nan)
    signals = np.column_stack(
        [
            side(s50 > s200, s50 < s200),
            side((e8 > e35) & (c > e8), (e8 < e35) & (c < e8)),
            side((macd > trigger) & (macd > 0), (macd < trigger) & (macd < 0)),
            side(c > h.rolling(20).max().shift(), c < low.rolling(20).min().shift()),
            side(momentum > 0.03, momentum < -0.03),
            side((adx > 22) & (plus > minus), (adx > 22) & (minus > plus)),
            side((tenkan > kijun) & (c > tenkan), (tenkan < kijun) & (c < tenkan)),
            side(c > e20 + 1.5 * scale, c < e20 - 1.5 * scale),
            side(z < -1.8, z > 1.8),
            side((c > s200) & (r2 < 15), (c < s200) & (r2 > 85)),
            side(
                (k < 0.35) & (k > d) & (k.shift() <= d.shift()),
                (k > 0.65) & (k < d) & (k.shift() >= d.shift()),
            ),
            side(cci < -150, cci > 150),
            side(change3 == -3, change3 == 3),
            side((low < prior_low) & (c > prior_low), (h > prior_high) & (c < prior_high)),
            side(inside & (c > h.shift()), inside & (c < low.shift())),
            side(quiet & (c > h.shift()), quiet & (c < low.shift())),
            side((low <= e20) & (c > e20) & (e20 > s50), (h >= e20) & (c < e20) & (e20 < s50)),
            side(
                (bear < 0) & (bear > bear.shift()) & (e20 > e20.shift()),
                (bull > 0) & (bull < bull.shift()) & (e20 < e20.shift()),
            ),
            side(
                (close_in_range > 0.85) & (c > prev) & (c > s50),
                (close_in_range < 0.15) & (c < prev) & (c < s50),
            ),
            side(
                (o < prev - 0.45 * scale.shift()) & (c > o),
                (o > prev + 0.45 * scale.shift()) & (c < o),
            ),
        ]
    ).astype(np.int8)
    features = np.column_stack(
        [
            (c - s50) / scale,
            (c - s200) / scale,
            (c - e20) / scale,
            momentum,
            v10,
            v60,
            r14 / 100,
            adx / 100,
            scale / c,
            z,
            ret,
            c.pct_change(5),
            close_in_range.fillna(0.5),
        ]
    )
    invalid = ~np.isfinite(features).all(axis=1)
    signals[invalid, :] = 0
    if signals.shape[1] != len(NAMES):
        raise RuntimeError("Strategy registry and signal columns disagree")
    return Panel(signals, features, atr.to_numpy())
