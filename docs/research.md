# Research method

## What the estimates mean

A forecast estimates net R for the active setup. Historical rule EV is the sample mean of completed trade returns after modeled costs. The same-side estimate restricts that sample to the proposed direction. The selector has its own two-year replay, with one active simulated position per instrument. These are three different quantities.

For a concrete example, 40% wins averaging +1.9 R and 60% other trades averaging −1.1 R give an empirical EV of 0.4 × 1.9 − 0.6 × 1.1 = +0.10 R. A trade risking $100 would have a $10 sample estimate. Individual outcomes can be negative even with positive EV.

### Event sequence

- Align on the most recent closed session, keeping at most 220 earlier bars for indicators. Discard unfinished bars. The price history checks flag discontinuities, missing recent bars, duplicates, non-positive values and conflicting ranges. Filtered highs or lows may be expanded by up to 50 basis points to encompass official opens or closes. The report counts changes.
- Use only current and earlier prices for signals. Skip days with unavailable features. Enter at the next session open and round the stop distance of 1.25 × ATR(14) up to a tick. The target is twice that distance. The paper runner uses a short-lived marketable limit within 0.20 ATR of the opening print. Slippage, missed fills and price changes between the opening print and order submission can separate realized results from the test.
- A gap through the stop exits at the open. A favorable gap past target pays at most the target. Otherwise a double touch loses 1 R before costs. The simulation treats the stop and target as standing orders and has no separate time exit.
- Each rule trades independently, with no overlapping trades within its path. Open trades at a sample boundary are excluded and counted. Each path restarts flat at the split. The final signal has no known exit. It is eligible for scoring only.

### The 20 candidate rules

The table describes the long side. The short side mirrors it using declining trends, upper extremes or opposite thresholds as appropriate. All levels are daily. Inspect [the signal code](../atlas/strategies.py) for exact arithmetic.

| # | Rule | Long signal |
| --- | --- | --- |
| 1 | SMA trend | 50-day mean above 200-day mean |
| 2 | EMA impulse | EMA 8 above EMA 35 and close above EMA 8 |
| 3 | MACD momentum | 12/26 MACD positive and above its 9-day signal |
| 4 | Donchian breakout | Close above the previous 20-day high |
| 5 | 63-day momentum | 63-session return exceeds 3% |
| 6 | ADX direction | ADX above 22 and positive directional movement dominates |
| 7 | Ichimoku lines | 9-bar midpoint above 26-bar midpoint and close above the faster line |
| 8 | Keltner expansion | Close above EMA 20 plus 1.5 ATR |
| 9 | Bollinger fade | Close more than 1.8 standard deviations below SMA 20 |
| 10 | RSI pullback | RSI 2 below 15 above the 200-day mean |
| 11 | Stochastic reversal | 14-day %K crosses above its three-day average below 35% |
| 12 | CCI extremes | 20-session commodity channel index below −150 |
| 13 | Three down or up | Three consecutive lower closes |
| 14 | Failed 10-day break | Low breaks the prior ten-day low and close recovers above it |
| 15 | Inside range break | Prior day inside its predecessor and current close above the prior high |
| 16 | Low-volatility release | Prior 10-day volatility below 80% of 60-day volatility and close above prior high |
| 17 | Moving-average retest | EMA 20 above SMA 50, low touches EMA 20 and close recovers |
| 18 | Elder ray recovery | Bear power negative and improving, with rising EMA 20 |
| 19 | Strong close | Close in top 15% of range, higher than yesterday and above SMA 50 |
| 20 | Gap exhaustion | Open more than 0.45 prior ATR lower and close above today's open |

### Model and holdout

On each study, a new 96-tree Extra Trees regressor is trained independently for that instrument. Inputs include strategy identity, side, normalized trend distances, momentum, volatility, RSI, ADX and closing range location. The label is the rule's realized return after costs in R. Observations from one signal date share total weight one. The model requires at least 250 closed training examples across rules and 100 distinct signal dates. Tree depth is capped at 7, each leaf needs 18 observations, and the random seed is 41.

Only exits strictly before the final two years enter training. The frozen model ranks active signals during the test without seeing future outcomes. A rule needs 20 completed training trades and positive training EV. A model forecast below +0.05 R results in abstention. The highest eligible forecast wins.

After the test, additional checks apply to the **current** candidate.

- At least 20 closed selector trades and 10 closed candidate-rule trades in the holdout. Both means must remain positive at twice the baseline modeled costs.
- At least 5 closed trades on the proposed side of that rule and a positive same-side mean.
- Positive forecast and same-side dollar EV after applying additional ticket cost or spread adjustments at the proposed size.

The holdout estimates the frozen selector before these retrospective checks. Using the same holdout for current acceptance means its results cannot independently validate the final filtered system. Repeated daily studies have overlapping samples. The path does not model cross-instrument competition for a daily order slot. Reserve untouched data or evaluate future paper fills before drawing conclusions.

### Costs and sizing

| Product | Historical round-trip model | Paper sizing adjustment |
| --- | --- | --- |
| US stock | 10 bp of entry notional | At least $2 per order pair |
| ETF | 8 bp | At least $2 per order pair |
| USD-quoted FX | 3 bp | At least $4 per order pair |
| Future | 1 bp plus $5 and two ticks per contract | Verify tick and contract point value |

These are explicit scenarios, not a quotation of broker fees. Spread is included in the baseline assumption. The sizing check raises the modeled cost when the current spread or ticket floor is higher. The extra cost is subtracted from the forecast and same-side historical estimates after multiplying each by dollar stop risk.

Drawdown is the largest drop from a previous peak of cumulative realized R. Trade count, mean win, mean non-win, win rate, sample standard error and double-cost EV appear in the JSON report. Standard error is descriptive and assumes independence that real trades may lack. Neither positive sample EV nor a pass is a statistical guarantee.

### Known sources of bias

The universe uses currently selected symbols. The backtest has no historical constituent membership, borrow availability, short fees, dividend transfers, cash interest, margin liquidation, FX carry or detailed futures roll accounting. Daily prices cannot establish intraday ordering or model a limit queue. Continuous futures may be revised, and settlements may arrive late. Unfinished trades can bias both directions. The selector is a baseline for testing and revision.
