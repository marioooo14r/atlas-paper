# Research method

## What the estimates mean

A forecast estimates net R for the active setup. Historical rule EV is the sample mean of completed trade returns after modeled costs. The same-side estimate restricts that sample to the proposed direction. The selector has its own two-year replay, with one active simulated position per instrument. These are three different quantities.

For a concrete example, 40% wins averaging +1.9 R and 60% other trades averaging −1.1 R give an empirical EV of 0.4 × 1.9 − 0.6 × 1.1 = +0.10 R. A trade risking $100 would have a $10 sample estimate. Individual outcomes can be negative even with positive EV.

### Event sequence

- Align on the most recent closed session, keeping at most 220 earlier bars for indicators. Discard unfinished bars. The price history checks flag discontinuities, missing recent bars, duplicates, non-positive values and conflicting ranges. Filtered highs or lows may be expanded by up to 50 basis points to encompass official opens or closes. The report counts changes.
- Use only current and earlier prices for signals. Skip days with unavailable features. Enter at the next session open and round the stop distance of 1.25 × ATR(14) up to a tick. The target is twice that distance. The paper runner uses a short-lived marketable limit within 0.20 ATR of the opening print. Slippage, missed fills and price changes between the opening print and order submission can separate realized results from the test.
- A gap through the stop exits at the open. A favorable gap past target pays at most the target. Otherwise a double touch loses 1 R before costs. The simulation treats the stop and target as standing orders and has no separate time exit.
- Each rule trades independently, with no overlapping trades within its path. Open trades at a sample boundary are excluded and counted. Each path restarts flat at the split. The final signal has no known exit. It is eligible for scoring only.

### Timing of later paper entries

Full-session mode keeps the same daily model, entry price bands and risk limits. The five-year study, calibration and walk-forward scores still use next-open fills. The runner refreshes the current session range as a separate veto. If a bracket modeled from the session open would already have touched its stop or target, the signal expires even if price has since returned. This range check cannot reconstruct tick ordering or guarantee that a late fill resembles the open.

Eligibility at a later time depends on intraday prices, spreads and account availability. This changes which signals could fill. Evaluating that timing requires independent intraday histories or forward paper observations. The shadow comparison still starts at the next full session after observation. It is not an intraday execution backtest.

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

Only exits strictly before the split enter training. Divide training into chronological thirds by signal date. A rule needs at least `min_train` closed trades (default and floor 20), three in each third, positive overall net EV and two positive thirds. Subtract `stability_weight` (default 0.20) times the population standard deviation of the three net means from the net model forecast for ranking. Reject a rank below +0.05 R. Use the adjusted score to prioritize candidates but never present the penalty as a fee or expected cash loss.

The frozen model selects one rule per symbol. Each rule's independent holdout path starts flat, as does the selector's. The report shows the unfiltered policy path, before current eligibility and dispatch checks. The current rule needs at least 10 test trades, the selector needs 20, and both must have positive EV at twice baseline costs. The direction must have at least five test observations and positive net EV. A worse-ranked rule cannot take the winner's place after a veto.

### Probability and expectancy

Within the final two years, pool only resolved holdout trades for the same instrument, rule and side. Count gross wins before cost. The estimated probability is the Laplace-smoothed frequency `(wins + 1) / (n + 2)`. Require at least `min_calibration` (8 by default, minimum 5) and both wins and non-wins. This estimates a group frequency, not an individualized probability for each model score.

Use W = mean positive gross R, L = absolute mean non-positive gross R, c = mean modeled round-trip cost in R. Require the strict inequality

```text
p(win) > (L + c) / (W + L) + safety_margin
```

The default margin is 0.03, or three percentage points. At sizing, use the larger of historical c and estimated ticket cost divided by dollar stop risk. Each cost enters the inequality once. The historical EV and ML labels already include costs. For sized EV only subtract incremental friction above the baseline (above historical average cost R for same-side EV, above modeled unit cost for the forecast).

The walk-forward Brier audit recalculates the probability before each holdout rule trade using only prior exits available at that signal close. Average squared differences from the subsequent binary gross outcome. Smaller values indicate lower prediction error. Pooling both sides for this diagnostic follows separate side calibrations. Missing samples appear as a dash. The price-only benchmark runs from the first tradable holdout open to the last completed close. Its percentage and a cumulative R curve have different denominators.

### Costs and sizing

Edit a private copy of [costs.json](../atlas/costs.json). All friction figures are illustrative round trips. Commission, spread and slippage in basis points multiply entry notional divided by 10,000. Add any USD per unit and ticks multiplied by tick size and point value. Each extra held session adds one financing charge in bp plus a roll allowance in USD per unit. An overnight bar is a proxy, so weekends do not multiply this charge.

| Class | Commission | Spread | Slippage | Financing or roll per extra bar | Minimum ticket pair |
| --- | --- | --- | --- | --- | --- |
| Stocks | 2 bp | 4 bp | 4 bp | 0.3 bp | $2 |
| ETFs including bond and commodity funds | 2 bp | 3 bp | 3 bp | 0.3 bp | $2 |
| FX | 0.6 bp | 1.4 bp | 1 bp | 0.5 bp | $4 |
| Futures | $5 per contract | 1 bp | 2 ticks | $0.10 per contract | $0 |

Historical costs are per unit. Size-dependent minimum ticket costs apply to the **total** modeled order pair at dispatch. Estimate holding time from the closed same-side trades. Replace the modeled spread only when the observed width is larger. Do not add a second full spread. Modeled size includes stop distance and estimated cost, subject to lot rules, 0.25% of USD equity, $500 planned risk and the lower of equity or $150,000 in gross notional. Gaps can exceed that budget.

`clusters` defines disjoint correlation groups. Unlisted products share one fallback group. The `cluster_fraction` default of 0.0025 limits absolute risk across a group, including pending parents. Opposite directions never offset each other. The flat-account and unresolved-order blocks take precedence even with spare cluster capacity. This is a conservative static grouping, not a correlation estimator.

### Forward shadows and limitations

Record active paper setups at the decision, including alternatives and vetoes. Freeze direction, stop distance, costs, and `shadow_bars` (default 10, allowed 1–252). The comparison starts at the first whole scheduled session after observation for **both** skipped and taken setups. This excludes the already-started decision bar. Apply the same gap and stop-first rules, then mark the remaining trade at the Nth completed close. Only later studies of that symbol can advance a shadow. Missing expected dates stay pending. Completed values never get rewritten. Shadows use per-unit cost assumptions without account sizing. They do not measure actual P&L.

The approximately 59 KB `atlas/sample.csv` uses a generated return path with NumPy seed 451 on 2019–2024 US trading dates. The demo observes two dates in a temporary journal and resolves only outcomes known by the second date. No broker-derived prices, identifiers or fills are included.

The current universe and repeated selection among 20 rules introduce selection risk. Reusing the last two years for calibration and acceptance makes those years development data for the final filtered system. Reserve untouched dates or use forward observations to evaluate it. Unresolved trades, overlapping decisions and revised continuous histories can introduce bias. Borrow, dividends, exact financing, roll mechanics and queue priority are outside the model. Standard errors are descriptive and cannot establish independence.
