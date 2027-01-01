# Atlas Paper v2.1

**Experimental research framework for supervised Interactive Brokers paper trading. Not financial advice.** There is no live mode. The 20 daily rules are candidates. A research pass, a simulated fill and a profitable trade are three different outcomes.

[![Python tests](https://github.com/marioooo14r/atlas-paper/actions/workflows/tests.yml/badge.svg)](https://github.com/marioooo14r/atlas-paper/actions/workflows/tests.yml)
[Research and rules](docs/research.md) · [Operation and recovery](docs/operations.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [MIT](LICENSE)

## Try it without an account

Extract the ZIP into a writable folder. Use Python 3.11–3.13. On Windows run `.\Start.cmd --demo` from PowerShell or double-click `Start.cmd` and choose **D**. The first setup installs dependencies from PyPI into a local virtual environment and needs internet. No TWS login, broker connection, credentials or model key is needed for the demo.

For any OS, install once with `python -m pip install -e .` inside a virtual environment. Then one command runs the complete offline demo.

```sh
python -m atlas --demo
```

The local HTML opens automatically. Use `--no-open` on a headless machine. Look in `reports/demo/latest.html` for two observations, resolved and pending shadow setups, and the five-year study. `atlas/sample.csv` is a redistributable synthetic OHLC series with anonymous symbol SAMPLE. It uses US session dates and seeded random prices. It contains no customer or exchange data. Demo decisions live in temporary storage and never enter your paper journal.

## Choose when Atlas can enter

After the connection and read-only checks below, select **4** in `Start.cmd`. Choose **F** for full sessions or **O** for the opening 15 minutes. A separate **Y** confirmation enables the supervised paper runner. **N** goes back.

**Full session** can start midday. Atlas studies each open market immediately and watches qualified setups roughly every five minutes. It also wakes when a selected market opens or reaches its entry cutoff. New submissions stop 90 seconds before the scheduled close or an earlier broker trading break. The console shows times in Bucharest and New York. Refresh the local report to see which setups are still marked *watching* and why.

The 20 rules still use the last completed daily candle. A fresh quote can make a pending setup eligible later. The entry must remain within 0.20 ATR of the opening print and 1.50 ATR of the prior close. A setup expires if the reported session range has already touched its modeled opening stop or target. A submitted, expired, cancelled or rejected order cannot be tried again. Both modes use the same local journal and attempt cap.

**Later entries are experimental.** The five-year test and win estimates assume next-open executions. They cannot establish the performance of entries made later in the day. See the [full-session guide](docs/operations.md#full-session-mode) for the CLI, safeguards and timing limitations.

## How Atlas evaluates an entry

Atlas requests up to six years of daily prices for each selected instrument. It uses the last five calendar years through the most recent **completed** session and requires 200 earlier seed bars for paper entries.

1. Simulate all 20 long/short rules from the next open. Count stops first on ambiguous bars. Include round-trip costs and a modeled charge per overnight bar.
2. Train a local Extra Trees model on the first three years. Penalize unstable returns across chronological thirds and exclude undersampled rules. Replay the frozen selector on the final two years.
3. Check sample counts, same-direction results, double-cost stress, and the calibrated gross win probability against break-even plus a safety margin. Recheck costs at the proposed size. Display expected net R and the sized dollar estimate before dispatch.
4. Process independently approved instruments in descending stability-adjusted score. Before **each** simulated bracket, verify the paper account, session, broker hours, contract, liquidity, risk, exposure, fresh quote, cash, positions, pending orders and local journal.
5. Record the decision, quote, order state and broker-reported execution details locally. Later scans can resolve earlier shadows. Read-only scans never send orders.

**50 is a ceiling on distinct parent attempts across all markets for one session date.** A bracket consumes one slot, including cancellations, rejections and unfilled entries. A risk veto consumes none. One daily winner per symbol means the default 25-symbol list can produce at most 25 attempts. The runner must be flat with zero pending orders before trying another candidate. It never forces a close or repeats a setup. A position that remains open can block the rest of the session.

## Windows and local reports

1. Stop older runners before upgrading. Keep `~/.atlas-paper/` intact. Verify the **Paper Trading** banner independently in TWS. In the paper API settings enable socket clients on localhost. Use 7497 for TWS Paper or 4002 for Gateway Paper. Keep **Read-Only API** enabled for testing and scans.
2. In `Start.cmd` choose your paper application. Option **1** tests the socket and shows masked account eligibility. Option **2** runs read-only research. Option **3** opens the latest report. Check instrument dates, errors and thresholds.
3. Option **4** is exclusively for supervised paper submissions and requires explicit confirmation, a dedicated flat USD-base account and a matching full DU or DUR ID entered locally. Order submission requires write access in the verified paper session. Never enable it on a live session. Ports and identifier patterns alone cannot certify a server. No password belongs in Atlas.
4. The console shows the session schedule, next check, attempts used and slots left. It refreshes while waiting. The HTML is a snapshot. Keep the computer awake with TWS running. Starting late in full-session mode considers current eligibility only.
5. Review `reports/latest.html` and `reports/latest.json`. Expand a session for every skip reason, then an instrument for the 20 rules. `reports/paper.html` and `paper.json` preserve the last paper report across later scans. `trades.csv` contains historical simulations only. Keep all output private.

**Ctrl+C and option 5 stop new entries only. Outstanding brackets and positions remain in TWS.** Inspect every fill, partial fill, cancellation and exit leg. Option 6 requires manual reconciliation. Never clear a journal to force a retry. See the [recovery checklist](docs/operations.md).

## Markets and timing

The table gives the **O** windows. **F** starts at the same time and can continue until the entry cutoff. On an ordinary US stock session, that means 09:30 through just before 15:58:30 New York time. Broker hours, holidays, early closes, the risk checks and data availability can further restrict entry.

| Instruments | Product | Typical opening window, New York |
| --- | --- | --- |
| AAPL, MSFT, NVDA, AMZN, GOOGL | US stocks | 09:30–09:45 |
| SPY, QQQ, IWM, XLF, XLK | Equity ETFs | 09:30–09:45 |
| TLT, IEF, SHY, LQD | Bond ETFs | 09:30–09:45 |
| GLD, SLV, DBC | Commodity ETFs | 09:30–09:45 |
| EURUSD, GBPUSD, AUDUSD | Spot FX | 17:15–17:30 Sunday through Thursday |
| MES, MNQ, MGC, MCL, ZN | Dated futures | Typically 18:00–18:15 the preceding evening |

US stocks and futures use XNYS and CMES calendars. The FX weekday calendar excludes January 1 and December 25. Product schedules can vary. Broker trading hours must also pass before routing. Sunday-evening FX and futures share Monday's session limit with US stocks. The local countdown applies DST independently for each city.

Futures use continuous history and an exact, dated contract match only. Missing exact expiry blocks routing. **MGC and ZN need a verified contract-specific first notice date** in your private configuration. No automatic roll or delivery management. The watchlist provides bond and commodity exposure through funds or futures. There is no cash-bond, physical commodity, crypto or options route.

## Configuration and reproducibility

Copy [atlas/costs.json](atlas/costs.json) to `costs.local.json` in the project root for private edits. The Windows launcher loads this copy for scan and paper modes. With the CLI, pass `--config costs.local.json`. Restart after changes. Illustrative defaults cover stock, ETF, FX and futures commission, spread, slippage and financing or roll assumptions. See [settings and units](docs/research.md). Copy `atlas/universe.toml` to `universe.local.toml` and pass `--watchlist universe.local.toml` for a custom list. Additional products require explicit specifications.

```sh
python -m atlas doctor
python -m atlas scan --symbols SPY,TLT,GLD,AAPL,EURUSD --open
python -m atlas replay data --symbols SPY --as-of 2026-12-28 --open
```

Append `--port 4002` for Gateway. Offline replay expects your own licensed, chronological `data/SYMBOL.csv` with `date,open,high,low,close` and YYYY-MM-DD session **closing** dates. Use regular US equity hours, FX midpoint and consistent rolled history. Provide at least five years, preferably six. A short warm-up is flagged. Replay has no order path.

## Limits of this evidence

Daily bars hide intraday sequencing, queue position, limit fill probability and partial executions. No simulation of borrow availability, dividends, exact carry calendars or individual futures rolls. The watchlist can introduce survivorship bias. The holdout also screens current picks, so it cannot independently validate the final filtered strategy. Overlapping signals and repeated testing can overstate confidence. A stop is not a guaranteed maximum loss. Paper results may differ from actual market execution.

Run `python -m pip install -e ".[test]"`, `python -m ruff check atlas tests` and `python -m pytest -q` for the offline suite. CI also runs the demo on Windows and Linux with Python 3.11 and 3.13. Tests use synthetic data and mocked broker responses. No automated test certifies your TWS installation.

Atlas Paper is independent of Interactive Brokers.
