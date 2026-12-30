# Operating the paper runner

## Connection checklist

1. Use a single local TWS Paper or IB Gateway Paper session. Match port 7497 or 4002. Leave client ID 83 unused by other tools.
2. Keep the workstation clock synchronized. Sign in through IBKR. Never pass a password or login token to Atlas.
3. Run `python -m atlas doctor`. The connection result covers the local socket and server time. The separate order check reports whether the account list fits the paper runner. Both the test and scan stay read-only. It does not confirm historical coverage, real-time quotes, order permissions or fills.
4. Run `python -m atlas scan --symbols SPY --open`. Review the exact dates and model results. Run a broader scan only after confirming the first feed.
5. For a supervised paper test, use a dedicated USD-base paper account with no positions or outstanding orders. Check both TWS's paper banner and the full DU or DUR account ID. Turn off the TWS read-only setting only in that session. Run `python -m atlas paper --symbols SPY --loop` or select paper mode in the launcher.
6. Keep the terminal and broker window visible. A pass in the report can still fail execution checks. TWS is the source of truth for actual simulated orders, fills and exposure.

## Reading the console

Option 4 verifies the account and prints the next opening immediately. The idle line refreshes about every ten seconds. Waiting means no evaluation has started for that opening. Scanning prints each ticker. SKIP prints a research reason. BLOCKED reports a prerequisite, lock or broker failure. SUBMITTED and UNFILLED are separate outcomes. Only an execution or a confirmed filled status constitutes an entry.

For example, at 22:20 in Bucharest on 29 December 2026 a full watchlist points to the FX window on 30 December at 00:15, which is 17:15 on 29 December in New York. The earlier US stock session is still open but its first 15 minutes are over. A stocks-only list points to the following stock opening. The countdown is based on the configured calendars. An exchange exception, unavailable history or a stale quote can still veto dispatch.

The default runner evaluates each selected market once per opening and processes a ranked queue of distinct symbols. While an earlier position is open it can wait for flatness inside that same window. It does not resubmit a previous daily setup. Slow scans can run past a deadline. Outside a window the bot does not catch up.

## Attempts and recovery

Set `attempt_limit` to an integer from 1 to 50. All symbols and markets share the trading session's closing date. Each symbol has at most one daily candidate. The three bracket legs use the same `ATLAS-YYYYMMDD-conId` reference. One local slot is reserved atomically before routing. Expiry, rejection, cancellation, partial fills, attached exits and later fills leave that single reservation intact. A crash between reservation and transmission can consume a slot without a broker order. This is intentional.

A local process lock excludes concurrent paper runners and prevents manual review during an active run. Stop v1 before running v2. Both versions use `~/.atlas-paper/sessions.sqlite3`. V2 imports legacy rows without deleting the original table. Never share a paper account between devices or different journal directories. Do not downgrade against an active journal.

New parents require no positions, pending orders, unresolved submissions or material foreign cash. A previously filled parent needs a verified completed exit or matching broker quantities when flat. Unknown Atlas references, missing fills and uncertain submissions require investigation. A clean expiry can permit another independent setup. A submission whose status is uncertain sets a persistent HALT.

1. Stop the runner, check paper TWS for fills, positions, FX balances, open orders and every bracket leg. The program does not liquidate or repair orders.
2. Keep the halt in place while anything is unresolved. Review the most recent paper report and broker records. The reloadable local journal is not a substitute for broker records.
3. Only after reconciling, use option 6 or `python -m atlas resume` and type `REVIEWED`. This acknowledges unresolved journal rows and clears the local halt. It does not free slots, cancel orders, or bypass subsequent flat, quote and broker checks.

## Reports and fees

Open `reports/latest.html` in a browser. The idle page is a timestamped snapshot. Use the console for live time remaining. A later scan updates the latest files, keeping the last paper snapshot under `reports/paper.html` and the accumulated journal. The dashboard lists symbol, rule, stage, observation time, reason, and available thresholds. Read-only results are separate from the paper history. Re-running a scan cannot turn it into an order.

Each dispatch records the signal close, two-sided quote, side and quantity. Each execution has its own price, size, time and commission plus fees in the reported currency. Entry slippage in bp is `10,000 × (fill − ask) / ask` for buys or `10,000 × (bid − fill) / bid` for sells. Positive means worse. Exit fills have no entry slippage calculation. A fee stays pending until a matching report arrives. Execution corrections replace prior revisions. The adapter listens while connected and refreshes available execution history during subsequent paper connections. It is disconnected while waiting between windows. Older broker records may be unavailable, so reconcile missing information in TWS. The report never substitutes modeled charges for missing fees.

## Futures checklist

The continuous and dated contracts must match by ID, venue, currency and symbol. Verify the multiplier, tick, prior price alignment and dated opening print. The report logs the exact mapping and buffer result. The earlier of the exact last trade, expiry and applicable first notice date governs. The guard blocks on or inside `roll_days` in calendar days. Original minimums still apply even when a smaller value is supplied.

The adapter requires a verified first notice date for MGC and ZN. In `costs.local.json` use `first_notice` keys of the form `SYMBOL:conId` with ISO `YYYY-MM-DD` values. Use the exact dated contract's ID from the mapping and verify the date with the exchange. No example dates ship as tradable defaults. Missing or contradictory dates block entry. MES, MNQ and MCL are treated as financially settled and still require an exact expiry. No substitution with another delivery month. Monitor all existing positions separately.

## What to check in TWS

Look for an order reference starting with `ATLAS-` and the session date. A long has a buy limit parent, a sell limit target above entry and a sell stop below. A short reverses the order sides and levels. The target and stop are linked to the parent. Check all three quantities. The first two messages are staged, and the final child transmits the group.

If the bracket acknowledgement is uncertain, Atlas locks new entries and attempts to cancel only a still-unfilled parent if it can. A fill can race a cancellation. **Inspect TWS immediately** for open exposure or an exit missing from the bracket. Verify remaining quantities on partial fills. Atlas never cancels unrelated orders or sends a second order to repair an uncertain state.

The machine-wide user directory `~/.atlas-paper/` stores session reservations and the entry lock. A process crash can leave a reserved entry that blocks later submissions. After inspecting all positions, fills and pending orders, run `python -m atlas resume` and type `REVIEWED`. This preserves that day's limit. Use only one runner and one computer with a dedicated account.

## Common blocks

| Message or symptom | What to check |
| --- | --- |
| Socket refused or timed out | Confirm TWS is signed in to paper, API socket clients are enabled, port matches, client ID 83 is free, and TWS has no pending prompts. |
| ID FORMAT OK | Atlas found one distinct DU or DUR ID with 4 to 12 digits. This only checks the format. Confirm the paper banner independently before enabling option 4. |
| NO-ID or MULTIPLE | Check whether TWS has finished loading and that only one dedicated paper account is connected. |
| U-ID, DU-FORMAT or OTHER-ID | The account format is unsupported. Check which TWS session owns the port. Never alter the ID to force an order. |
| MISMATCH | Enter the complete DU or DUR ID shown by TWS Paper, including the R when present. Do not edit the prefix guard to accept a live ID. |
| No historical bars or error 162 | Inspect market data permissions, history availability, broker messages and request pacing. Wait before retrying. |
| Ambiguous contract or error 200 | Inspect ticker, venue, currency and primary exchange. The runner will not pick among several matches. |
| Frozen or delayed feed | Review API data permissions. A displayed last price is insufficient for a paper entry. |
| Outside the window | The runner only enters near the start of the instrument's session. Use scan for diagnostics at other times. |
| No approved entries | Look at the forecast, sample counts, same-side EV and double-cost columns. Several consecutive empty days can occur. |
| Flat account check | Inspect all positions, manual orders and foreign currency balances. No automatic closing or conversion is performed. |
| No valid lot | Verify contract size and risk budget. Rounding up would exceed a limit. |
| Contract inside expiry buffer | Check the specific contract in TWS. The bot does not switch to a different delivery month in order to force a trade. |
| HALT | Inspect orders and positions before clearing the lock. Never delete the journal to retry an order. |

## API references

- [IBKR TWS API configuration](https://www.interactivebrokers.com/campus/trading-lessons/installing-configuring-tws-for-the-api/)
- [IBKR paper account limitations](https://www.interactivebrokers.com/support/faq/content/limitations-paper-trading-account-35807733)
- [IBKR continuous futures restrictions](https://www.interactivebrokers.com/support/faq/content/use-continuous-futures-via-tws-73502971)
- [IBKR historical data limitations](https://www.interactivebrokers.com/docs/tws-api/doc/md/market-data-limitations)
- [IBKR bracket order transmission](https://www.interactivebrokers.com/docs/tws-api/order-types/bracket-orders)
- [IBKR order types by product](https://www.interactivebrokers.com/en/trading/ordertypes.php)
- [ib_async documentation](https://ib-api-reloaded.github.io/ib_async/)
- [IBKR execution IDs, corrections and historical request limits](https://www.interactivebrokers.com/docs/tws-api/doc/order-management/execution-details)
- CME contract specifications for [MES](https://www.cmegroup.com/markets/equities/sp/micro-e-mini-sandp-500/specs), [MNQ](https://www.cmegroup.com/markets/equities/nasdaq/micro-e-mini-nasdaq-100/specs) and [MCL](https://www.cmegroup.com/markets/energy/crude-oil/micro-wti-crude-oil/specs)
