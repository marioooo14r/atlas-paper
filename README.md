# Atlas Paper

**Daily strategy selection for Interactive Brokers paper trading.** Atlas tests 20 long/short rules on each instrument, trains a small model locally, then records which candidate it would take or why it would stay flat. The order runner is optional. There is no live-account mode.

| Coverage | Research | Execution |
| --- | --- | --- |
| 25 instruments in the starter watchlist | Five calendar years of daily bars plus indicator history | One simulated bracket attempt per session date |
| Stocks, ETFs, spot FX and dated futures | Extra Trees regression, chronological test and double-cost check | Local TWS Paper or IB Gateway Paper |
| Rates and commodities through funds or futures | Expected value in R and a dollar estimate for a sized entry | Entry limit, stop and profit target |

This is experimental software for supervised simulation. The rules are candidates, with no claim that these are the best strategies or that the system is profitable. An order can lose more than its planned stop. The integration tests use a mocked broker and cannot establish how a specific TWS installation will fill an order.

## First run on Windows

1. Install 64-bit Python 3.13, 3.12 or 3.11. Extract the entire project into a writable folder.
2. Sign in to **Paper Trading** in Trader Workstation. In Classic TWS, go to **Edit → Global Configuration → API → Settings**. Enable **ActiveX and Socket Clients**, keep local connections only, and check the paper socket port. Use **7497** for TWS or **4002** for IB Gateway. Leave **Read-Only API** enabled for your first scan.
3. Double-click `Start.cmd`. The first run creates a local virtual environment and installs the dependencies. Choose your paper app, then **1** to check the connection and **2** to run a read-only scan.
4. Look for `CONNECTION   OK` and a separate `ORDER CHECK` line. The connection test and the scan are read-only even when the ID format passes. A locked order check does not block historical data requests. Open any ticker in the report. Check the data dates, test portion, one-direction results and reasons for rejection. If a security lacks sufficient history or permissions it is skipped.
5. For simulated submissions only, use a dedicated, flat, USD-base paper account. Verify the paper banner and account, turn off **Read-Only API** in the **paper session only**, and select **4** in the launcher. Confirm paper entry mode and enter the full matching `DU` or `DUR` account ID locally, including every letter. Keep TWS and the console running.

The launcher never asks for an IBKR password. No cloud model, paid AI subscription or model key is needed. IBKR API access and market data permissions are separate requirements. The free demo and delayed quotes may not be sufficient.

## PowerShell

Run from the extracted project directory. If the launcher already installed dependencies, skip the first two commands.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m atlas doctor
.\.venv\Scripts\python.exe -m atlas scan --symbols SPY,TLT,GLD,AAPL,EURUSD --open
```

Append `--port 4002` to a connected command for IB Gateway. The example below can submit simulated orders during scheduled windows. Without `--loop`, paper mode checks only the current window.

```powershell
.\.venv\Scripts\python.exe -m atlas paper --loop
```

Press **Ctrl+C** to stop the runner. To persistently disable new entries from another terminal, run the following.

```powershell
.\.venv\Scripts\python.exe -m atlas halt
```

**Stopping the program leaves positions and submitted orders in TWS.** Inspect the paper account, especially after rejection, partial fill, loss of connection or an application crash. Check the stop and target against the actual filled quantity. After reconciling, `python -m atlas resume` clears the local lock and retains the daily reservation.

On Linux or macOS, use `python3 -m venv .venv`, `source .venv/bin/activate`, then `python -m pip install -e .` and `python -m atlas scan`.

## What gets tested

For each opening window Atlas requests six years from IBKR. Up to 220 preceding sessions seed the indicators. The rolling five-year sample ends on the most recent completed session. A paper order needs at least 200 bars before the test window. The current unfinished bar supplies only an opening reference for entry checks.

1. Simulate all 20 rules with signals at the close and entry at the next open. Count stops before targets on an ambiguous bar. Include adverse gaps and estimated costs.
2. Fit an Extra Trees regressor on resolved trades from the first three years. It estimates net return per unit of risk using market conditions, direction and strategy identity.
3. Freeze the model. Test the selection process and each rule over the final two years. No label crosses the split. Report unresolved trades separately.
4. Pick the highest forecast among eligible active rules. Veto weak, expensive or undersampled picks. Among passing instruments at the same opening, only the highest forecast advances to order checks.
5. Verify the broker session, account, open orders, positions, price, quoted spread, lot size and risk limit. Write the proposed order and estimated EV to disk before submission.

**1 R** is the intended dollar distance from entry to stop, excluding fees. If the model estimates +0.12 R for a position risking $100, the forecast is +$12 before any additional ticket-cost adjustment. That is an estimate across comparable outcomes. It is not a promised profit on one trade. A model forecast and the historical average can disagree.

See [Research notes and all 20 rules](docs/research.md) for formulas, minimum samples and limitations. The reported selector results are per instrument. They do not represent returns on a combined, executable portfolio.

## Supported markets

| Instruments | Trade route | Scheduled window in New York time |
| --- | --- | --- |
| AAPL, MSFT, NVDA, AMZN, GOOGL | US stocks through SMART | First 15 minutes from the regular open, usually 09:30 |
| SPY, QQQ, IWM, XLF, XLK | US ETFs | Same equity session |
| TLT, IEF, SHY, LQD | Bond ETFs | Same equity session |
| GLD, SLV, DBC | Commodity ETFs | Same equity session |
| EURUSD, GBPUSD, AUDUSD | USD-quoted spot FX through IDEALPRO | 17:15–17:30 Sunday through Thursday |
| MES, MNQ, MGC, MCL, ZN | Dated micro index, gold, oil and Treasury futures | First 15 minutes of the CME session, usually from 18:00 the evening before |

Futures use continuous history and require a matching dated front contract for the order. The bot skips a contract near expiry or when its multiplier, tick, price or contract identity cannot be verified. No automatic rolls or delivery management. Monitor expiry and first notice dates yourself.

Bond exposure uses funds and Treasury futures. There is no individual cash-bond order path. IBKR's bracket product list does not include bonds. Direct physical commodities, non-USD settlement, options and crypto are outside this version. API history, live quotes, simulated order support and trading permissions can vary by symbol and account.

To edit the watchlist, copy `atlas/universe.toml` to `universe.local.toml`, edit it and supply `--watchlist universe.local.toml`. Only add US stocks or ETFs that fit the existing session and tick assumptions. Futures and FX need explicit specifications in `atlas/markets.py`.

## Reports and offline replay

Each run writes `reports/latest.html`, `reports/latest.json` and `reports/trades.csv`. The ledger separates independent rule tests from the ML selector. Use `--out reports/run-01` to keep a separate run. All files stay local. Keep private output under `reports/`.

To replay your own licensed daily data, put one file per ticker in `data/`, for example `data/SPY.csv`. Use columns `date,open,high,low,close` in chronological order. The date must be the YYYY-MM-DD **session closing date**. Use regular hours for stocks, FX midpoint and a consistent rolled series for futures. Supply at least five years, preferably six. A replay with a short warm-up discloses the lost bars. Replay never connects to IBKR.

```powershell
.\.venv\Scripts\python.exe -m atlas replay data --symbols SPY,TLT --as-of 2026-12-28 --open
```

## Operating limits

- Use localhost and the two default paper ports. Orders require one distinct account with `DU` or `DUR` followed by 4–12 digits, and an exact match to the ID you enter locally. Check the TWS paper banner independently. Ports and naming conventions alone cannot certify an external server.
- Default planned stop risk plus modeled cost is at most 0.25% of USD equity or $500, whichever is smaller. Gross exposure is capped at equity or $150,000. Minimum lot sizes can block orders.
- The runner requires a flat, dedicated account. It checks positions, non-USD cash, existing orders and prior Atlas executions. Do not mix it with manual orders or a second trading application.
- One local reservation per **session date** spans all markets. A Sunday-evening FX attempt can consume Monday's slot. Data errors or risk vetoes can leave a session empty.
- The parent limit expires after 75 seconds. Both exits are GTC. The runner watches the initial fill or expiry, then returns control to TWS. Later changes, partial fills, broker restarts and contract expiry require supervision. There is no automatic liquidation or position repair.
- `--loop` checks opening windows while your computer is awake. It makes one pass per window. It does not keep a machine online, bypass login or recover a missed session.

See the [paper checklist and troubleshooting guide](docs/operations.md). The [contributing guide](CONTRIBUTING.md) explains offline tests. This project is independent of Interactive Brokers and distributed under the [MIT license](LICENSE).
