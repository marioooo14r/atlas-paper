"""Entrypoint for offline replay, read-only research and supervised paper sessions."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
import webbrowser
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd

from .broker import Broker
from .markets import NY, Blocked, clock, universe, window
from .report import clean, summary, write_reports
from .research import research
from .risk import PAPER_ID, PAPER_PORTS, Journal


def parser():
    p = argparse.ArgumentParser(
        prog="atlas-paper", description="Daily signals for an IBKR paper session"
    )
    sub = p.add_subparsers(dest="command", required=True)
    for name, description in [
        ("scan", "Read IBKR history and write a decision report. Never send orders."),
        ("paper", "Enable guarded paper entries during the first 15 minutes of a session."),
        ("replay", "Test local CSV files without a broker connection."),
        (
            "doctor",
            "Test the local IBKR socket and clock, then report paper eligibility separately.",
        ),
        ("halt", "Persistently block new entries. Existing orders and positions remain in TWS."),
        ("resume", "Remove an entry lock after manual reconciliation in TWS."),
    ]:
        s = sub.add_parser(name, help=description, description=description)
        if name in ("halt", "resume"):
            continue
        if name != "replay":
            s.add_argument("--port", type=int, choices=PAPER_PORTS, default=7497)
        if name == "doctor":
            continue
        s.add_argument("--symbols", help="Comma-separated watchlist subset, e.g. SPY,TLT,EURUSD")
        s.add_argument("--watchlist", type=Path, help="Custom TOML watchlist")
        s.add_argument(
            "--out", type=Path, default=Path("reports"), help="Private local report directory"
        )
        s.add_argument(
            "--open", action="store_true", help="Open HTML results in the default browser"
        )
        if name == "paper":
            s.add_argument(
                "--loop", action="store_true", help="Wait for openings while this process runs"
            )
        if name == "replay":
            s.add_argument(
                "folder", type=Path, help="Folder containing SYMBOL.csv for each selected ticker"
            )
            s.add_argument(
                "--as-of",
                type=date.fromisoformat,
                required=True,
                help="Last complete YYYY-MM-DD session",
            )
    return p


def message(exc):
    if isinstance(exc, ConnectionRefusedError):
        return "Socket refused. Sign in to TWS Paper, enable socket clients and check the port."
    if isinstance(exc, TimeoutError):
        return "IBKR timed out. Check TWS API settings, client ID 83, popups and market data permissions."
    return clean(str(exc) or type(exc).__name__)


def show(result):
    print(summary(result), flush=True)
    for reason in result.reasons:
        print("    " + reason)


def finish(args, results, errors, source, execution):
    print(execution, flush=True)
    target = write_reports(args.out, results, errors, source, execution)
    print(f"Report  {target.resolve()}", flush=True)
    if args.open:
        webbrowser.open(target.resolve().as_uri())
    return 0 if results else 2


def replay(args, items):
    results, errors = [], {}
    for ins in items:
        try:
            raw = pd.read_csv(args.folder / f"{ins.symbol}.csv")
            r = research(window(raw, args.as_of, ins.sec), ins)
            show(r)
            results.append(r)
        except Exception as exc:
            errors[ins.symbol] = message(exc)
            print(f"{ins.symbol}  SKIP  {errors[ins.symbol]}")
    return finish(
        args,
        results,
        errors,
        "Offline CSV replay / daily bars",
        "Read-only replay. No broker connection or orders.",
    )


def run_connected(args, items, account=None, journal=None):
    results, studies, errors = [], [], {}
    execution = "Read-only scan. No orders." if not account else "No approved entry. No order sent."
    source = "IBKR / daily prices / " + ("paper session" if account else "read-only scan")
    with Broker(args.port, account) as b:
        now = b.now()
        if account:
            print(f"Paper ID matched   {now.astimezone(NY):%Y-%m-%d %H:%M:%S %Z}", flush=True)
        else:
            print("READ-ONLY SCAN  |  Orders disabled", flush=True)
            print(b.diagnostic(), flush=True)
        if account:
            items = [i for i in items if clock(i.sec, now).accepts(now)]
            if not items:
                print("Outside all selected entry windows. No orders.")
                return 0
            journal.check(clock(items[0].sec, now).session)
        for ins in items:
            try:
                s = b.study(ins)
                studies.append(s)
                results.append(s.result)
                show(s.result)
            except Exception as exc:
                errors[ins.symbol] = message(exc)
                print(f"{ins.symbol}  SKIP  {errors[ins.symbol]}", flush=True)
            if not b.ib.isConnected():
                raise Blocked("Lost connection during research. Entry blocked.")
            b.ib.sleep(0.35)
        candidates = [s for s in studies if s.result.approved]
        if account and candidates:
            # One order attempt. Do not shop for another ticker after a risk veto.
            chosen = max(candidates, key=lambda s: s.result.candidate.forecast)
            symbol = chosen.result.instrument.symbol
            proposed = []

            def before(p, local):
                text = (
                    f"{symbol} / {local} / {chosen.result.candidate.name}\n"
                    f"{p.action} {p.quantity} limit {p.limit:.10g} | stop {p.stop:.10g} | target {p.target:.10g}\n"
                    f"Stop risk ${p.risk:.2f} + estimated cost ${p.cost:.2f} | spread {p.spread_bps:.2f} bp\n"
                    f"Net model EV ${p.forecast_usd:+.2f} | same-side test EV ${p.empirical_usd:+.2f}"
                )
                proposed.append(text)
                print("Preflight\n" + text, flush=True)
                write_reports(args.out, results, errors, source, text + "\nUnconfirmed. Check TWS.")

            try:
                status = b.submit(chosen, journal, before)
                execution = (
                    proposed[0]
                    + f"\nIBKR entry status: {status}. Verify fills and both exits in TWS."
                )
            except Exception as exc:
                errors[symbol] = message(exc)
                execution = "\n".join(proposed + [f"Entry stopped for {symbol}. {message(exc)}"])
                finish(args, results, errors, source, execution)
                return 2
    return finish(args, results, errors, source, execution)


def paper(args, items):
    journal = Journal()
    if journal.halt.exists():
        raise Blocked(f"Entry lock is active at {journal.halt}. Check TWS before resuming.")
    account = os.environ.get("ATLAS_PAPER_ACCOUNT", "").strip().upper()
    if not account:
        account = (
            input(
                "Check the Paper Trading banner. Enter the full DU or DUR account ID locally, never a password: "
            )
            .strip()
            .upper()
        )
    if not PAPER_ID.fullmatch(account):
        raise Blocked(
            "Enter the full DU or DUR paper account ID with 4 to 12 digits. Keep the letters."
        )
    print("Checking paper account | one attempt per session | Ctrl+C stops new entries only")
    if not args.loop:
        return run_connected(args, items, account, journal)
    # Verify the chosen account up front, even if markets are shut.
    with Broker(args.port, account) as b:
        b.now()
        print("Paper ID matched. Waiting for scheduled entry windows.", flush=True)
    seen = set()
    last_wait = None
    while True:
        if journal.halt.exists():
            raise Blocked("Entry lock detected. Review any existing orders and positions in TWS.")
        now = datetime.now(UTC)
        clocks = {i.sec: clock(i.sec, now) for i in items}
        ready = [
            i
            for i in items
            if clocks[i.sec].accepts(now) and (i.sec, clocks[i.sec].session) not in seen
        ]
        if ready:
            seen.update((i.sec, clocks[i.sec].session) for i in ready)
            try:
                run_connected(args, ready, account, journal)
            except (Blocked, OSError, TimeoutError) as exc:
                print("Session skipped. " + message(exc), flush=True)
        waiting = [c.opening for c in clocks.values() if c.opening > now]
        if waiting and min(waiting) != last_wait:
            last_wait = min(waiting)
            print(
                f"Next scheduled window {last_wait:%Y-%m-%d %H:%M %Z}. Keep TWS and this process open.",
                flush=True,
            )
        time.sleep(20)


def main(argv=None):
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    try:
        if args.command == "doctor":
            with Broker(args.port) as b:
                now = b.now()
                print(
                    f"CONNECTION   OK  |  localhost port {args.port}  |  "
                    f"{now.astimezone(NY):%Y-%m-%d %H:%M:%S %Z}"
                )
                print("READ-ONLY    Option 2 can request history. No orders are enabled here.")
                print(b.diagnostic())
            return 0
        if args.command == "halt":
            journal = Journal()
            journal.lock("User requested an entry halt")
            print(
                f"New entries blocked at {journal.halt}. Check existing orders and positions in TWS."
            )
            return 0
        if args.command == "resume":
            journal = Journal()
            if (
                input("After checking all fills, positions and exits in paper TWS, type REVIEWED: ")
                != "REVIEWED"
            ):
                raise Blocked("Lock unchanged")
            journal.resume()
            print("Entry lock removed. Session reservations remain in force.")
            return 0
        items = universe(args.watchlist, args.symbols)
        if args.command == "replay":
            return replay(args, items)
        if args.command == "scan":
            return run_connected(args, items)
        return paper(args, items)
    except KeyboardInterrupt:
        print("\nStopped. Any submitted orders and positions remain in TWS.")
        return 130
    except Exception as exc:
        print(f"STOP  {message(exc)}", file=sys.stderr)
        return 2
