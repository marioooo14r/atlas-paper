"""Entrypoint for offline replay, read-only research and supervised paper sessions."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
import webbrowser
from datetime import UTC, date, datetime, timedelta
from getpass import getpass
from pathlib import Path

import pandas as pd

from .broker import Broker, Occupied, Study, flat_nav, future_delivery
from .config import DEFAULT, load
from .dashboard import snapshot
from .markets import (
    MARKETS,
    NY,
    Blocked,
    Waiting,
    clock,
    countdown,
    local_times,
    next_window,
    period,
    universe,
    window,
)
from .report import clean, summary, write_reports
from .research import research
from .risk import PAPER_ID, PAPER_PORTS, Journal
from .shadow import advance, capture, decided, decision, rows_for, save, stage_for, watches


def parser():
    p = argparse.ArgumentParser(
        prog="atlas-paper",
        allow_abbrev=False,
        description="Daily signals for an IBKR paper session",
    )
    p.add_argument(
        "--demo", action="store_true", help="Run synthetic offline demo and open its local report"
    )
    sub = p.add_subparsers(dest="command", required=True)
    for name, description in [
        ("demo", "Offline demo"),
        ("scan", "Read IBKR history and write a decision report. Never send orders."),
        ("paper", "Guarded paper entries at the opening or throughout the session."),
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
        if name not in ("demo", "replay"):
            s.add_argument("--port", type=int, choices=PAPER_PORTS, default=7497)
        if name == "doctor":
            continue
        if name != "demo":
            s.add_argument(
                "--symbols", help="Comma-separated watchlist subset, e.g. SPY,TLT,EURUSD"
            )
            s.add_argument("--watchlist", type=Path, help="Custom TOML watchlist")
        s.add_argument(
            "--out", type=Path, default=Path("reports"), help="Private local report directory"
        )
        if name != "demo":
            s.add_argument(
                "--open", action="store_true", help="Open HTML results in the default browser"
            )
        if name == "paper":
            s.add_argument(
                "--loop", action="store_true", help="Keep watching eligible markets while running"
            )
            s.add_argument(
                "--full-session",
                action="store_true",
                help="Allow entries during market hours. With --loop check pending setups every five minutes.",
            )
        s.add_argument("--config", type=Path, help="Local copy of costs.json")
        if name == "demo":
            s.add_argument("--no-open", action="store_true", help="Do not launch a browser")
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


def finish(args, results, errors, source, execution, dashboard=None):
    print(execution, flush=True)
    target = write_reports(args.out, results, errors, source, execution, dashboard)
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


def demo(args):
    """Two as-of observations in a temporary journal, no personal state or broker."""
    from tempfile import TemporaryDirectory

    from .markets import instrument

    raw = pd.read_csv(Path(__file__).with_name("sample.csv"))
    ins = instrument("SAMPLE", "etfs", args.settings)
    with TemporaryDirectory() as tmp:
        journal = Journal(Path(tmp), args.settings)
        for offset in (-25, -1):
            last = date.fromisoformat(raw.date.iloc[offset])
            stamp = datetime.combine(last, datetime.min.time(), NY).replace(hour=17)
            w = window(raw, last, "STK")
            result = research(w, ins)
            session = clock(ins.sec, stamp)
            study = Study(result, session, None, None, w.frame)
            advance(journal, study, stamp)
            capture(
                journal,
                result,
                last,
                stamp,
                ("demo", "Offline observation only", None) if result.approved else None,
            )
        show(result)
        return finish(
            args,
            [result],
            {},
            "Offline demo / synthetic daily bars",
            "Two historical observations. No IBKR session or actual orders. Sample outcomes only.",
            snapshot(journal, last, "Offline demo"),
        )


def preflight(args, results, errors, source, journal, study, plan, local):
    r = study.result
    text = (
        f"{r.instrument.symbol} / {local} / {r.candidate.name}\n"
        f"{plan.action} {plan.quantity} limit {plan.limit:.10g} | stop {plan.stop:.10g} | target {plan.target:.10g}\n"
        f"Stop risk ${plan.risk:.2f} + estimated cost ${plan.cost:.2f} | spread {plan.spread_bps:.2f} bp\n"
        f"Net model EV ${plan.forecast_usd:+.2f} | same-side test EV ${plan.empirical_usd:+.2f}"
    )
    print("Preflight\n" + text, flush=True)
    write_reports(
        args.out,
        results,
        errors,
        source,
        text + "\nUnconfirmed. Check TWS.",
        snapshot(journal, study.session.session, "Paper preflight"),
    )
    return text


def wait_between(b, study, journal):
    """Only poll exposure here, with no order attempts or changes to existing orders."""
    while study.session.accepts(b.now()):
        if journal.halt.exists():
            raise Blocked("Halt active while waiting for account to flatten")
        try:
            flat_nav(b.ib, b.verify())
            return
        except Occupied:
            print("WAITING  Previous entry still has exposure or pending orders.", flush=True)
            b.ib.sleep(10)
    raise Blocked("Entry window ended with prior exposure or pending orders")


def dispatch(b, journal, candidates, args, results, errors, source, *, full_session=False):
    lines = []
    stop = None
    waiting = False
    occupied = None
    for study in sorted(candidates, key=lambda s: s.result.candidate.score, reverse=True):
        result = study.result
        symbol = result.instrument.symbol
        day = study.session.session
        stage, reason, reference = "session", "", None
        if stop:
            stage, reason = "blocked", stop
        else:
            try:
                if full_session:
                    journal.check(day, symbol)
                    if occupied:
                        raise Occupied(occupied)
                    flat_nav(b.ib, b.verify())
                elif waiting and args.loop:
                    wait_between(b, study, journal)
                waiting = False
                status = b.submit(
                    study,
                    journal,
                    lambda p, local: lines.append(
                        preflight(args, results, errors, source, journal, study, p, local)
                    ),
                    full_session=full_session,
                )
                stage = "unfilled" if "without fills" in status else "submitted"
                reason = status
                waiting = status.startswith("Filled /")
            except Exception as exc:
                reason = message(exc)
                if full_session and isinstance(exc, Waiting) and not journal.halt.exists():
                    stage = "watching"
                    if isinstance(exc, Occupied):
                        occupied = reason
                else:
                    stage = stage_for(
                        reason, "risk" if isinstance(exc, Blocked) else "data / broker"
                    )
                    errors[symbol] = reason
                if journal.halt.exists() or not b.ib.isConnected() or not isinstance(exc, Blocked):
                    stop = f"Further entries blocked after {symbol}: {reason}"
        with journal.db() as db:
            prior = db.execute(
                "SELECT ref,state FROM entries WHERE day=? AND symbol=?", (str(day), symbol)
            ).fetchone()
            if prior:
                reference = prior["ref"]
                if prior["state"] in ("review", "reserved"):
                    stage = "unconfirmed"
        if full_session:
            row = next(
                row
                for row in rows_for(result, day, datetime.now(UTC), (stage, reason, reference))
                if row["rule"] == result.candidate.name
            )
            save(journal, row)
        else:
            capture(journal, result, day, datetime.now(UTC), (stage, reason, reference))
        line = f"{symbol}  {stage.upper()}  {reason}  |  {journal.counter(day)}"
        lines.append(line)
        print(line, flush=True)
        if stage == "watching":
            continue
        write_reports(
            args.out,
            results,
            errors,
            source,
            "\n".join(lines),
            snapshot(journal, day, "Paper decisions"),
        )
    return lines


def run_connected(args, items, account=None, journal=None):
    results, studies, errors, current = [], [], {}, []
    source = "IBKR / daily prices / " + ("paper session" if account else "read-only scan")
    journal = journal or Journal(settings=args.settings)
    with Broker(args.port, account) as b:
        now = b.now()
        watches(journal, now, recover=bool(account))
        day = clock(items[0].sec, now).session
        if account:
            print(f"Paper ID matched   {now.astimezone(NY):%Y-%m-%d %H:%M:%S %Z}", flush=True)
            b.sync(journal)
        else:
            print("READ-ONLY SCAN  |  Orders disabled", flush=True)
            print(b.diagnostic(), flush=True)
        for ins in items:
            session = clock(ins.sec, now)
            if account:
                if not session.accepts(now):
                    current.append(
                        decision(
                            session.session, ins.symbol, now, "session", "Outside 15-minute window"
                        )
                    )
                    continue
                day = session.session
                if decided(journal, day, ins.symbol):
                    current.append(
                        decision(day, ins.symbol, now, "session", "Already evaluated. No retry.")
                    )
                    continue
            try:
                print(f"SCANNING  {ins.symbol}", flush=True)
                s = b.study(ins)
            except Exception as exc:
                reason = message(exc)
                errors[ins.symbol] = reason
                row = decision(session.session, ins.symbol, now, "data / broker", reason)
                if account:
                    save(journal, row)
                else:
                    current.append(row)
                print(f"{ins.symbol}  SKIP  {reason}", flush=True)
                continue
            results.append(s.result)
            show(s.result)
            advance(journal, s, now)
            if not account:
                current.extend(rows_for(s.result, s.session.session, now))
                if ins.sec == "FUT":
                    try:
                        future_delivery(b.ib, ins, s.details.contract, s.session.session, journal)
                    except (Blocked, OSError, TimeoutError) as exc:
                        errors[ins.symbol] = message(exc)
                        current.append(
                            decision(s.session.session, ins.symbol, now, "roll", message(exc))
                        )
            elif s.session != session:
                save(
                    journal,
                    decision(day, ins.symbol, now, "session", "Session changed during scan"),
                )
            elif s.result.approved:
                studies.append(s)
            else:
                capture(journal, s.result, day, now)
            b.ib.sleep(0.35)
        if account:
            lines = dispatch(b, journal, studies, args, results, errors, source)
            if b.ib.isConnected() and not journal.halt.exists():
                try:
                    b.sync(journal)
                except Exception as exc:
                    errors["reconciliation"] = message(exc)
            state = "Paper scan complete" if not journal.halt.exists() else "Paper blocked"
            if lines:
                execution = "\n".join(lines)
            elif not results and not errors:
                state = "Outside window / already evaluated"
                execution = "No new evaluation. No order sent."
            else:
                execution = "No approved entry. No order sent."
            execution += "\n" + journal.counter(day)
        else:
            execution = "Read-only scan. No orders."
            state = "Read-only scan complete"
    return finish(args, results, errors, source, execution, snapshot(journal, day, state, current))


FULL_SOURCE = (
    "IBKR Paper / full session · Five-year tests model next-open entries. "
    "Later execution timing is experimental."
)
POLL_INTERVAL = timedelta(minutes=5)


def full_pass(b, journal, args, items, cache, periods, now):
    """Study each symbol once per session, then refresh only the pre-order conditions."""
    pending = watches(journal, now)
    active = {sec: p for sec, p in periods.items() if p.active(now)}
    for key in list(cache):
        sec = cache[key].result.instrument.sec
        if sec not in active or key[0] != active[sec].day:
            del cache[key]
    errors, candidates = {}, []
    for ins in items:
        if journal.halt.exists():
            raise Blocked("Halt active during full-session scan")
        if ins.sec not in active:
            continue
        slot = active[ins.sec]
        day, symbol = slot.day, ins.symbol
        key = (day, symbol)
        watch = pending.get(key)
        if not watch and decided(journal, day, symbol):
            continue
        if key not in cache:
            print(f"SCANNING  {symbol}  |  five-year daily study", flush=True)
            try:
                s = b.study(ins)
                stamp = b.now()
                if s.session.session != day or not slot.active(stamp):
                    raise Blocked("Entry window changed during research")
                if watch and (
                    not s.result.approved
                    or watch != (s.result.candidate.name, s.result.candidate.side, ins.sec)
                ):
                    raise Blocked("Daily setup changed since the last watch. No substitution.")
                advance(journal, s, stamp)
            except Exception as exc:
                if not b.ib.isConnected() or journal.halt.exists():
                    raise
                reason = errors[symbol] = message(exc)
                save(
                    journal,
                    decision(
                        day,
                        symbol,
                        now,
                        stage_for(reason, "data / broker"),
                        reason,
                        watch[0] if watch else "",
                    ),
                )
                print(f"{symbol}  BLOCKED  {reason}", flush=True)
                continue
            cache[key] = s
            show(s.result)
            if not watch:
                selection = (
                    ("watching", "Awaiting execution checks", None) if s.result.approved else None
                )
                capture(journal, s.result, day, stamp, selection, cutoff=slot.cutoff)
            b.ib.sleep(0.35)
        if cache[key].result.approved:
            candidates.append(cache[key])
    results = [s.result for s in cache.values()]
    lines = dispatch(b, journal, candidates, args, results, errors, FULL_SOURCE, full_session=True)
    return results, errors, lines


def next_check(periods, now, pending):
    """A new market opening or a closing cutoff can interrupt the five-minute timer."""
    boundaries = [t for p in periods.values() for t in (p.opening, p.cutoff) if t > now]
    if pending:
        boundaries.append(now + POLL_INTERVAL)
    return min(boundaries) if boundaries else now


def wait_for_check(b, journal, target):
    # Use the verified broker time as the initial reference. Host and broker
    # clocks can differ by a few seconds. Avoid a tight loop just before open.
    until = time.monotonic() + (target - b.now()).total_seconds()
    while True:
        if journal.halt.exists():
            raise Blocked("Entry lock detected. Review any existing orders and positions in TWS.")
        b.verify()
        seconds = until - time.monotonic()
        if seconds <= 0:
            return
        print(
            f"WAITING  {timedelta(seconds=int(seconds))} until the next check    ",
            end="\r" if sys.stdout.isatty() else "\n",
            flush=True,
        )
        b.ib.sleep(min(10, seconds))


def full_session(args, items, journal, account):
    """Keep receiving execution callbacks while monitoring overlapping market sessions."""
    cache = {}
    with Broker(args.port, account) as b:
        print(
            "Paper ID matched. FULL SESSION  |  daily signals, five-minute execution checks",
            flush=True,
        )
        while True:
            if journal.halt.exists():
                raise Blocked("Entry lock detected. Review TWS.")
            b.verify()
            now = b.now()
            periods = {sec: period(sec, now) for sec in sorted({i.sec for i in items})}
            status = []
            for p in periods.values():
                label = "SCANNING until" if p.active(now) else "WAITING until"
                t = p.cutoff if p.active(now) else p.opening
                line = f"{MARKETS[p.sec]}  {label}  {local_times(t)}  |  session {p.day}"
                status.append(line)
                print(line + "  |  " + journal.counter(p.day), flush=True)
            first = min(periods.values(), key=lambda p: p.opening)
            b.sync(journal)
            results, errors, lines = full_pass(b, journal, args, items, cache, periods, now)
            if not journal.halt.exists() and b.ib.isConnected():
                b.sync(journal)
            end = b.now() if b.ib.isConnected() else datetime.now(UTC)
            pending = watches(journal, end)
            count = sum(key in pending for key in cache)
            target = next_check(periods, now, count)
            state = "Paper full session" if first.active(now) else "Waiting for opening"
            blocked = journal.halt.exists() or not b.ib.isConnected()
            if blocked:
                state = "Paper blocked"
                lines.append(
                    "HALT active or disconnected. Check outstanding orders and positions in TWS."
                )
            elif count:
                lines.append(
                    f"WATCHING  {count} qualified daily setups. No retry after an attempt."
                )
            elif first.active(now):
                lines.append("No further eligible daily setups in the current markets.")
            if args.loop and not blocked:
                lines.append(f"Next check  {local_times(max(end, target))}")
            lines.append(journal.counter(first.day))
            code = finish(
                args,
                results,
                errors,
                FULL_SOURCE,
                "\n".join(status + lines),
                snapshot(journal, first.day, state),
            )
            args.open = False
            if not args.loop or blocked:
                return 2 if blocked else code
            wait_for_check(b, journal, target)


def paper(args, items):
    journal = Journal() if args.settings is DEFAULT else Journal(settings=args.settings)
    with journal.exclusive():
        return paper_exclusive(args, items, journal)


def paper_exclusive(args, items, journal):
    if journal.halt.exists():
        raise Blocked("Entry lock is active. Check TWS before resuming.")
    account = os.environ.get("ATLAS_PAPER_ACCOUNT", "").strip().upper()
    if not account:
        prompt = "Check Paper Trading. Enter full DU or DUR account ID locally, never a password: "
        account = (getpass(prompt) if sys.stdin.isatty() else input(prompt)).strip().upper()
    if not PAPER_ID.fullmatch(account):
        raise Blocked(
            "Enter the full DU or DUR paper account ID with 4 to 12 digits. Keep the letters."
        )
    print(
        f"Checking paper account | maximum {journal.limit} attempts per session | Ctrl+C stops new entries only"
    )
    if getattr(args, "full_session", False):
        return full_session(args, items, journal, account)
    if not args.loop:
        return run_connected(args, items, account, journal)
    with Broker(args.port, account) as b:
        now = b.now()
        print("Paper ID matched.", flush=True)
        initial = next_window([i.sec for i in items], now)
        print(countdown(initial, now) + "  |  " + journal.counter(initial[2]), flush=True)
        b.sync(journal)
    seen = set()
    last_slot = None
    while True:
        if journal.halt.exists():
            raise Blocked("Entry lock detected. Review any existing orders and positions in TWS.")
        now = datetime.now(UTC)
        slot = next_window([i.sec for i in items], now, seen)
        opening, sec, day = slot
        line = countdown(slot, now) + "  |  " + journal.counter(day)
        if last_slot == slot and sys.stdout.isatty() and opening > now:
            print("\r" + line.split("  |  ")[0].ljust(75), end="", flush=True)
        else:
            print("\n" + line, flush=True)
        if opening <= now:
            seen.add((sec, day))
            try:
                run_connected(args, [i for i in items if i.sec == sec], account, journal)
            except (Blocked, OSError, TimeoutError) as exc:
                print(f"BLOCKED  {message(exc)}", flush=True)
                save(journal, decision(day, sec, now, "blocked", message(exc)))
                write_reports(
                    args.out,
                    [],
                    {sec: message(exc)},
                    "IBKR / paper",
                    message(exc),
                    snapshot(journal, day, "Paper blocked"),
                )
            last_slot = slot
            continue
        if last_slot is None:
            write_reports(
                args.out,
                [],
                {},
                "Paper / waiting snapshot",
                line,
                snapshot(journal, day, "Waiting for opening"),
            )
        last_slot = slot
        time.sleep(min(10, max(0.1, (opening - now).total_seconds())))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--demo" in argv and argv[:1] != ["--demo"]:
        parser().error("--demo must be the first argument")
    if argv[:1] == ["--demo"]:
        argv[0] = "demo"
    args = parser().parse_args(argv)

    # ib_async may include account IDs in broker messages.
    class Mask(logging.Formatter):
        def format(self, record):
            return clean(super().format(record))

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.StreamHandler) and handler.stream is sys.stderr:
            handler.setFormatter(Mask("%(levelname)s %(message)s"))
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
            with journal.exclusive():
                journal.resume()
            print("Entry lock removed. Session reservations remain in force.")
            return 0
        args.settings = load(args.config) if args.config else DEFAULT
        if args.command == "demo":
            args.open = not args.no_open
            if args.out == Path("reports"):
                args.out = Path("reports/demo")
            return demo(args)
        items = universe(args.watchlist, args.symbols, args.settings)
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
