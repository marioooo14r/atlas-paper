# Operating the paper runner

## Connection checklist

1. Use a single local TWS Paper or IB Gateway Paper session. Match port 7497 or 4002. Leave client ID 83 unused by other tools.
2. Keep the workstation clock synchronized. Sign in through IBKR. Never pass a password or login token to Atlas.
3. Run `python -m atlas doctor`. The connection result covers the local socket and server time. The separate order check reports whether the account list fits the paper runner. Both the test and scan stay read-only. It does not confirm historical coverage, real-time quotes, order permissions or fills.
4. Run `python -m atlas scan --symbols SPY --open`. Review the exact dates and model results. Run a broader scan only after confirming the first feed.
5. For a supervised paper test, use a dedicated USD-base paper account with no positions or outstanding orders. Check both TWS's paper banner and the full DU or DUR account ID. Turn off the TWS read-only setting only in that session. Run `python -m atlas paper --symbols SPY --loop` or select paper mode in the launcher.
6. Keep the terminal and broker window visible. A pass in the report can still fail execution checks. TWS is the source of truth for actual simulated orders, fills and exposure.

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
