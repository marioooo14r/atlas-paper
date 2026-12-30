"""Private SQLite paper ledger. No account IDs, raw client logs or market bar cache."""

from __future__ import annotations

import math
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .config import DEFAULT, number
from .markets import Blocked

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
  day TEXT NOT NULL, symbol TEXT NOT NULL, ref TEXT UNIQUE, state TEXT NOT NULL,
  status TEXT NOT NULL, risk REAL, side TEXT, quantity REAL, signal REAL, bid REAL, ask REAL,
  created TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(day,symbol)
);
CREATE TABLE IF NOT EXISTS executions (
  ref TEXT NOT NULL, part TEXT NOT NULL, revision INTEGER, leg TEXT, time TEXT,
  qty REAL, price REAL, fee REAL, currency TEXT, slippage REAL, PRIMARY KEY(ref,part)
);
CREATE TABLE IF NOT EXISTS mappings (
  day TEXT, symbol TEXT, series INTEGER, contract INTEGER, local TEXT, expiry TEXT,
  notice TEXT, buffer INTEGER, status TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(day,symbol,contract)
);
CREATE TABLE IF NOT EXISTS decisions (
  day TEXT, symbol TEXT, rule TEXT, stamp TEXT, stage TEXT, reason TEXT,
  model TEXT, outcome REAL, through TEXT, resolution TEXT, ref TEXT,
  PRIMARY KEY(day,symbol,rule)
);
"""


def clean(message):
    return re.sub(r"(?i)(?:D?UR?[0-9]{4,}|(?<![a-z0-9])D?UR?[0-9]+)", "[account]", str(message))


def exposure(settings, symbol, risk, nav, positions=(), pending=()):
    """No diversification credit for opposite directions or outstanding parents."""
    group = settings.cluster(symbol)
    if not math.isfinite(nav) or nav <= 0:
        raise Blocked("Invalid NAV for cluster risk")
    total = 0.0
    for name, value in [*positions, *pending, (symbol, risk)]:
        if value is None or not math.isfinite(value) or value < 0:
            raise Blocked("Unknown portfolio exposure")
        if settings.cluster(name) == group:
            total += value
    cap = settings.cluster_fraction * nav
    if total > cap + 1e-8:
        raise Blocked(f"Correlated risk {group}: USD {total:.2f} > {cap:.2f}")
    return total


class Journal:
    def __init__(self, path=None, settings=DEFAULT):
        self.home = Path(path) if path is not None else Path.home() / ".atlas-paper"
        self.home.mkdir(exist_ok=True, parents=True, mode=0o700)
        self.file = self.home / "sessions.sqlite3"
        self.halt = self.home / "HALT"
        self.settings = settings
        self.limit = number(settings.attempt_limit, 1, 50, integer=True)
        with self.db() as db:
            db.executescript(SCHEMA)
            # Retain the v1 source intact. A previously reviewed row must stay reviewed.
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='attempts'"
            ).fetchone():
                db.execute("""INSERT OR IGNORE INTO entries(day,symbol,state,status,created)
                    SELECT day,symbol,CASE
                      WHEN status IN ('reserved','review required') THEN 'review'
                      WHEN status LIKE 'Filled /%' THEN 'open'
                      ELSE 'legacy' END,status,created FROM attempts""")

    @contextmanager
    def db(self, write=False):
        db = sqlite3.connect(self.file, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    @contextmanager
    def exclusive(self):
        """OS lease for an entire paper run or manual review. Released even on crash."""
        with (self.home / "runner.lock").open("a+b") as owner:
            try:
                if os.name == "nt":
                    import msvcrt

                    owner.seek(0)
                    msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise Blocked("Another Atlas paper runner or reviewer holds the lock") from exc
            yield

    def lock(self, why):
        self.halt.write_text(clean(why) + "\n", encoding="utf-8")

    def resume(self):
        # The CLI requires explicit manual reconciliation. Never remove counted slots.
        with self.db(True) as db:
            db.execute("""UPDATE entries SET state='reviewed'
                WHERE state IN ('review','reserved','open')""")
            self.halt.unlink(missing_ok=True)

    def usage(self, day):
        with self.db() as db:
            used = db.execute("SELECT count(*) FROM entries WHERE day=?", (str(day),)).fetchone()[0]
        return dict(
            session=str(day), used=used, remaining=max(0, self.limit - used), limit=self.limit
        )

    def counter(self, day):
        u = self.usage(day)
        return f"Attempts {u['used']}/{u['limit']}  |  {u['remaining']} remaining"

    def _guard(self, db, day, symbol):
        if self.halt.exists():
            raise Blocked("Entry lock active. Review TWS first.")
        if db.execute("SELECT 1 FROM entries WHERE state IN ('reserved','review')").fetchone():
            raise Blocked("Unresolved submission. Check TWS before resuming.")
        if db.execute(
            "SELECT 1 FROM entries WHERE day=? AND symbol=?", (str(day), symbol)
        ).fetchone():
            raise Blocked(f"Duplicate setup for {symbol} on {day}. No retry.")
        n = db.execute("SELECT count(*) FROM entries WHERE day=?", (str(day),)).fetchone()[0]
        if n >= min(self.limit, 50):
            raise Blocked(f"Session cap reached: {n}/{self.limit}")
        return db.execute("SELECT coalesce(max(rowid),0) FROM entries").fetchone()[0]

    def check(self, day, symbol=None):
        with self.db() as db:
            return self._guard(db, day, symbol)

    def reserve(
        self,
        day,
        symbol,
        *,
        version=None,
        ref=None,
        p=None,
        q=None,
        signal=None,
        nav=None,
        stamp=None,
        deadline=None,
    ):
        with self.db(True) as db:
            actual = self._guard(db, day, symbol)
            if version is not None and version != actual:
                raise Blocked("Another process changed exposure during preflight")
            positions = [
                tuple(row)
                for row in db.execute("SELECT symbol,risk FROM entries WHERE state='open'")
            ]
            pending = [
                tuple(row)
                for row in db.execute("SELECT symbol,risk FROM entries WHERE state='reserved'")
            ]
            if p is not None:
                exposure(self.settings, symbol, p.risk + p.cost, nav, positions, pending)
            if positions or pending:
                raise Blocked("Outstanding exposure needs reconciliation")
            if ref and db.execute("SELECT 1 FROM entries WHERE ref=?", (ref,)).fetchone():
                raise Blocked("Order reference already reserved")
            if deadline is not None and time.monotonic() >= deadline:
                raise Blocked("Quote or opening window expired while reserving")
            db.execute(
                """INSERT INTO entries
                (day,symbol,ref,state,status,risk,side,quantity,signal,bid,ask,created)
                VALUES (?,?,?,'reserved','reserved',?,?,?,?,?,?,coalesce(?,CURRENT_TIMESTAMP))""",
                (
                    str(day),
                    symbol,
                    ref,
                    p.risk + p.cost if p else None,
                    p.action if p else None,
                    p.quantity if p else None,
                    signal,
                    q.bid if q else None,
                    q.ask if q else None,
                    stamp,
                ),
            )

    def record(self, day, status, symbol):
        if status == "review required":
            state = "review"
        elif status.startswith("Filled /"):
            state = "open"
        elif status == "Entry cancelled or expired without fills":
            state = "unfilled"
        elif status == "Entry and one exit filled, other exit cancelled":
            state = "closed"
        else:
            raise Blocked("Unrecognized terminal status")
        with self.db(True) as db:
            cur = db.execute(
                """UPDATE entries SET status=?,state=?
                WHERE day=? AND symbol=? AND state='reserved'""",
                (clean(status), state, str(day), symbol),
            )
            if cur.rowcount != 1:
                raise Blocked("Reservation changed during submission. Verify TWS.")

    def mapping(self, day, symbol, series, contract, local, expiry, notice, buffer, status):
        with self.db(True) as db:
            db.execute(
                """INSERT OR REPLACE INTO mappings
              (day,symbol,series,contract,local,expiry,notice,buffer,status) VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    str(day),
                    symbol,
                    series,
                    contract,
                    clean(local),
                    expiry,
                    notice,
                    buffer,
                    clean(status),
                ),
            )

    def fill(self, fill, account):
        """One IB execution per row. Only a matching commission report supplies a fee."""
        e = fill.execution
        ref = e.orderRef or ""
        if not ref.startswith("ATLAS-") or e.acctNumber != account:
            return
        with self.db(True) as db:
            row = db.execute("SELECT * FROM entries WHERE ref=?", (ref,)).fetchone()
            if not row:
                return
            if not e.execId or e.side not in ("BOT", "SLD", "BUY", "SELL"):
                raise Blocked("Invalid execution identity")
            buy = e.side in ("BOT", "BUY")
            entry = buy == (row["side"] == "BUY")
            qty, price = float(e.shares), float(e.price)
            if not all(math.isfinite(x) and x > 0 for x in (qty, price)):
                raise Blocked("Invalid execution price or size")
            # Four-part execution IDs use the last component for corrections.
            prefix, _, last = e.execId.rpartition(".")
            part, revision = (
                (prefix, int(last))
                if e.execId.count(".") == 3 and last.isdigit()
                else (e.execId, 0)
            )
            report = fill.commissionReport
            fee = None
            if report and report.execId == e.execId and report.commissionAndFees is not None:
                value = float(report.commissionAndFees)
                if math.isfinite(value) and abs(value) < 1e100:
                    fee = value
            basis = row["ask" if buy else "bid"]
            slip = (1 if buy else -1) * (price - basis) / basis * 10000 if entry else None
            db.execute(
                """INSERT INTO executions VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(ref,part) DO UPDATE SET
                revision=excluded.revision,leg=excluded.leg,time=excluded.time,
                qty=excluded.qty,price=excluded.price,slippage=excluded.slippage,
                fee=CASE WHEN excluded.revision>revision THEN excluded.fee ELSE coalesce(excluded.fee,fee) END,
                currency=CASE WHEN excluded.revision>revision THEN excluded.currency ELSE coalesce(excluded.currency,currency) END
                WHERE excluded.revision>=revision""",
                (
                    ref,
                    part,
                    revision,
                    "entry" if entry else "exit",
                    e.time.isoformat(),
                    qty,
                    price,
                    fee,
                    report.currency if fee is not None else None,
                    slip,
                ),
            )

    def reconcile_flat(self, day, refs):
        """Call only after confirming no broker positions, open orders or FX balances."""
        with self.db(True) as db:
            known = {r[0] for r in db.execute("SELECT ref FROM entries WHERE day=?", (str(day),))}
            if any(ref.startswith(f"ATLAS-{day:%Y%m%d}-") and ref not in known for ref in refs):
                raise Blocked("Unmatched Atlas execution for this session. Reconcile TWS.")
            for row in db.execute("SELECT * FROM entries WHERE state='open'").fetchall():
                totals = dict(
                    db.execute(
                        "SELECT leg,sum(qty) FROM executions WHERE ref=? GROUP BY leg",
                        (row["ref"],),
                    ).fetchall()
                )
                if not row["quantity"] or any(
                    totals.get(leg) != row["quantity"] for leg in ("entry", "exit")
                ):
                    raise Blocked(
                        "Missing complete entry and exit fills. Reconcile TWS before resuming."
                    )
                db.execute("UPDATE entries SET state='closed' WHERE ref=?", (row["ref"],))

    def snapshot(self):
        with self.db() as db:
            return {
                name: [dict(row) for row in db.execute(query)]
                for name, query in {
                    "entries": "SELECT * FROM entries ORDER BY rowid DESC",
                    "fills": "SELECT ref,leg,time,qty,price,fee,currency,slippage FROM executions ORDER BY time DESC",
                    "mappings": "SELECT * FROM mappings ORDER BY rowid DESC",
                    "decisions": """SELECT day,symbol,rule,stamp,stage,reason,outcome,through,resolution,ref,
                        model IS NOT NULL AS tracked FROM decisions ORDER BY day DESC,rowid DESC""",
                }.items()
            }
