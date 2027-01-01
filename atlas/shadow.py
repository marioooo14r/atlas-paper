"""Forward-only paired paper research, separate from the actual execution ledger."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date, datetime

from .config import Costs
from .journal import clean
from .markets import NY, Blocked, clock, schedule
from .research import bar_exit, gates, risk_distance


def stage_for(reason, default="risk"):
    text = reason.lower()
    for stage, tokens in [
        ("unconfirmed", ("halt.", "unresolved", "reconcile", "reservation changed")),
        (
            "session",
            ("window", "session cap", "duplicate setup", "trading hours", "lock active", "outside"),
        ),
        ("roll", ("first notice", "expiry", "front", "roll guard", "continuous", "future")),
        ("cost", ("spread", "double cost", "cost gate", "execution cost", "net ev")),
        (
            "data / broker",
            (
                "quote",
                "opening print",
                "market data",
                "delayed",
                "connection",
                "socket",
                "timeout",
                "identity",
                "api ",
                "contract",
                "broker minimum",
                "account mismatch",
            ),
        ),
    ]:
        if any(t in text for t in tokens):
            return stage
    return default


def decision(day, symbol, stamp, stage, reason, rule="", ref=None):
    return dict(
        day=str(day),
        symbol=symbol,
        stamp=stamp.isoformat(),
        stage=stage,
        reason=clean(reason),
        rule=rule,
        ref=ref,
    )


def rows_for(result, day, stamp, selection=None):
    """Keep the original candidate choice. Do not substitute a runner-up after a veto."""
    rows = []
    for rule in result.rules:
        if not rule.side:
            continue
        if rule is result.candidate and selection is not None:
            stage, reason, ref = selection
        else:
            failures = gates(rule, result.policy)
            if failures:
                reason = " | ".join(failures)
                stage = stage_for(failures[0], "strategy")
            elif rule is not result.candidate:
                stage, reason = (
                    "competition",
                    f"Rank {rule.score:.4f}R vs selected {result.candidate.score:.4f}R",
                )
            else:
                stage, reason = "read-only", "Research passed. Orders disabled."
            ref = None
        rows.append(
            decision(
                day,
                result.instrument.symbol,
                stamp,
                stage,
                ("Long | " if rule.side == 1 else "Short | ") + reason,
                rule.name,
                ref,
            )
        )
    return rows or [
        decision(
            day,
            result.instrument.symbol,
            stamp,
            "no signal",
            "No active rule at the completed close",
        )
    ]


def save(journal, row, model=None):
    with journal.db(True) as db:
        db.execute(
            """INSERT INTO decisions(day,symbol,rule,stamp,stage,reason,ref,model)
            VALUES (:day,:symbol,:rule,:stamp,:stage,:reason,:ref,:model)
            ON CONFLICT(day,symbol,rule) DO UPDATE SET
                stamp=excluded.stamp,stage=excluded.stage,reason=excluded.reason,ref=excluded.ref
            WHERE decisions.stage='watching' AND decisions.ref IS NULL
            AND decisions.outcome IS NULL""",
            {**row, "model": json.dumps(model, allow_nan=False) if model else None},
        )


def decided(journal, day, symbol):
    with journal.db() as db:
        return bool(
            db.execute(
                """SELECT 1 FROM decisions WHERE day=?1 AND symbol=?2
                   UNION ALL SELECT 1 FROM entries WHERE day=?1 AND symbol=?2 LIMIT 1""",
                (str(day), symbol),
            ).fetchone()
        )


def capture(journal, result, day, stamp, selection=None, *, cutoff=None):
    """Freeze parameters and the first strictly future opening before any outcome is known."""
    ins = result.instrument
    first = next(
        d for d, o, _ in schedule(ins.sec, stamp.astimezone(NY).date()) if o > stamp and d > day
    )
    sides = {r.name: r.side for r in result.rules}
    for row in rows_for(result, day, stamp, selection):
        model = None
        if row["rule"]:
            model = dict(
                first=str(first),
                horizon=ins.settings.shadow_bars,
                risk=risk_distance(result.atr, ins.tick),
                side=sides[row["rule"]],
                cost=asdict(ins.costs),
                tick=ins.tick,
                multiplier=ins.multiplier,
                sec=ins.sec,
            )
            if row["stage"] == "watching":
                if cutoff is None:
                    raise Blocked("A session cutoff is required to watch a setup")
                model["cutoff"] = cutoff.isoformat()
        save(journal, row, model)


def watches(journal, now, *, recover=True):
    """Resolve expired watches or a crash after reservation. Never reopen a decision."""
    pending = {}
    with journal.db(True) as db:
        rows = db.execute("""SELECT d.rowid AS id, d.day, d.symbol, d.rule, d.model, d.reason,
                       e.state, e.ref, e.status
                FROM decisions d LEFT JOIN entries e ON d.day=e.day AND d.symbol=e.symbol
                WHERE d.stage='watching'""").fetchall()
        for r in rows:
            data = json.loads(r["model"])
            key = (date.fromisoformat(r["day"]), r["symbol"])
            if r["state"]:
                if not recover:  # Only the exclusive paper runner may reconcile a reservation.
                    continue
                stage = {"unfilled": "unfilled", "open": "submitted", "closed": "submitted"}.get(
                    r["state"], "unconfirmed"
                )
                reason = "Recovered from the session journal. " + r["status"]
            elif now >= datetime.fromisoformat(data["cutoff"]):
                stage, reason = "session", "Entry window ended. Last check: " + r["reason"]
            else:
                pending[key] = (r["rule"], data["side"], data["sec"])
                continue
            db.execute(
                "UPDATE decisions SET stage=?, reason=?, ref=? WHERE rowid=?",
                (stage, clean(reason), r["ref"], r["id"]),
            )
    return pending


def outcome(model, frame):
    """Only contiguous completed sessions can advance a shadow. Never bridge missing bars."""
    first = date.fromisoformat(model["first"])
    risk, side = model["risk"], model["side"]
    costs = Costs(**model["cost"])
    rows = frame.loc[str(first) :].iloc[: model["horizon"]]
    expected = first
    for i, bar in enumerate(rows.itertuples()):
        day = bar.Index.date()
        if day != expected:
            return None
        if i == 0:
            entry = float(bar.open)
        hit = bar_exit(entry, risk, side, bar.open, bar.high, bar.low)
        if hit or i + 1 == model["horizon"]:
            gross, reason = hit or (side * (bar.close - entry) / risk, "horizon close")
            charge = costs.unit(entry, model["tick"], model["multiplier"], i)
            return float(gross - charge / (risk * model["multiplier"])), str(day), reason
        expected = next(d for d, _, _ in schedule(model["sec"], day) if d > day)
    return None


def advance(journal, study, now):
    if study.completed is None:
        return
    ins = study.result.instrument
    closed = min(study.session.closed, clock(ins.sec, now).closed)
    frame = study.completed.loc[: str(closed)]
    with journal.db() as db:
        rows = db.execute(
            """SELECT rowid,model FROM decisions WHERE symbol=?
            AND model IS NOT NULL AND outcome IS NULL""",
            (ins.symbol,),
        ).fetchall()
    for row in rows:
        model = json.loads(row["model"])
        if model["sec"] != ins.sec:
            continue
        resolved = outcome(model, frame)
        if resolved:
            with journal.db(True) as db:
                db.execute(
                    """UPDATE decisions SET outcome=?,through=?,resolution=?
                    WHERE rowid=? AND outcome IS NULL""",
                    (*resolved, row["rowid"]),
                )


def comparison(snapshot):
    """A submission alone never counts as a taken trade."""
    taken = {x["ref"] for x in snapshot["fills"] if x["leg"] == "entry"}
    taken.update(
        x["ref"] for x in snapshot["entries"] if x["state"] in ("closed", "open") and x["ref"]
    )
    groups = {"taken": [], "skipped": [], "unfilled": [], "unconfirmed": []}
    for row in snapshot["decisions"]:
        if not row["tracked"] or row["stage"] == "watching":
            continue
        group = "skipped"
        if row["ref"]:
            group = (
                "taken"
                if row["ref"] in taken
                else ("unfilled" if row["stage"] == "unfilled" else "unconfirmed")
            )
        groups[group].append(row["outcome"])
    summary = {}
    for group, values in groups.items():
        complete = [v for v in values if v is not None]
        summary[group] = {
            "resolved": len(complete),
            "pending": len(values) - len(complete),
            "mean_r": sum(complete) / len(complete) if complete else None,
        }
    return summary
