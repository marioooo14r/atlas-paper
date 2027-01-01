"""Small, script-free local audit dashboard. Escape every broker-derived field."""

from collections import defaultdict
from html import escape

from .journal import clean
from .shadow import comparison


def safe(x):
    return escape(clean(x)) if x is not None else "—"


def num(x):
    return f"{x:,.6f}".rstrip("0").rstrip(".") if x is not None else "—"


def snapshot(journal, day, state, current=()):
    data = journal.snapshot()
    return dict(
        **data,
        state=state,
        usage=journal.usage(day),
        current=list(current),
        groups=comparison(data),
    )


def table(headers, rows):
    headings = "".join(f"<th>{safe(v)}</th>" for v in headers)
    body = "".join("<tr>" + "".join(f"<td>{safe(v)}</td>" for v in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{headings}</tr></thead><tbody>{body}</tbody></table></div>'


def decisions(rows):
    if not rows:
        return "<p>No decisions recorded for this view.</p>"
    return table(
        ["Symbol", "Rule", "Stage", "Reason", "Observed", "Model R", "Model exit"],
        [
            [
                r["symbol"],
                r["rule"] or "—",
                r["stage"],
                r["reason"],
                r["stamp"][:19] + " " + r["stamp"][19:],
                "—" if r["stage"] == "watching" else num(r.get("outcome")),
                "Awaiting decision"
                if r["stage"] == "watching"
                else (r.get("resolution") or ("Pending" if r.get("tracked") else "—")),
            ]
            for r in rows
        ],
    )


def block(title, html, opened=False):
    return f'<details class="audit" {"open" if opened else ""}><summary>{safe(title)}</summary><section>{html}</section></details>'


def panel(d):
    if not d:
        return ""
    u = d["usage"]
    state = d["state"]
    demo = state == "Offline demo"
    label = "Demo observations" if demo else "Paper decision history"
    content = f"""<div class="rail"><div><small>SESSION · {safe(u["session"])}</small>
       <b>{safe(state)}</b></div><div><small>ENTRY ATTEMPTS</small><b>{u["used"]} / {u["limit"]}</b></div>
       <div><small>REMAINING</small><b>{u["remaining"]}</b></div></div>"""
    if d["current"]:
        content += block(
            "Current scan · research only"
            if state.startswith("Read-only")
            else "Current session checks",
            decisions(d["current"]),
            True,
        )
    content += f"<h2>{label}</h2>"
    groups = defaultdict(list)
    for r in d["decisions"]:
        groups[r["day"]].append(r)
    if not groups:
        content += "<p>No paper decisions recorded. Waiting and read-only scans never count as paper attempts.</p>"
    for entry in d["entries"]:
        groups.setdefault(entry["day"], [])
    for i, day in enumerate(sorted(groups, reverse=True)):
        rows = groups[day]
        entries = [r for r in d["entries"] if r["day"] == day]
        fills = {f["ref"] for f in d["fills"] if f["leg"] == "entry"}
        n = sum(e["ref"] in fills or e["state"] in ("closed", "open") for e in entries)
        summary = (
            f"{day}  /  {len(rows)} decisions  /  {len(entries)} attempts  /  {n} confirmed entries"
        )
        watching = sum(r["stage"] == "watching" for r in rows)
        if watching:
            summary += f"  /  {watching} watching"
        if not entries:
            summary += "  /  No order sent"
        elif not n:
            summary += "  /  No confirmed fill"
        content += block(summary, decisions(rows), i == 0)
    content += """<h2>Shadow comparison <small>MODELED · NET R</small></h2>
    <p>Same forward model for each cohort, starting at the first full session after observation.
    Setups still marked watching are excluded. Correlated rule signals can overlap.
    Pending or missing bars have no realized score.</p>"""
    content += table(
        ["Cohort", "Resolved", "Pending", "Mean net R"],
        [
            [k.title(), v["resolved"], v["pending"], num(v["mean_r"])]
            for k, v in d["groups"].items()
        ],
    )
    content += "<h2>IBKR paper executions <small>BROKER REPORTS ONLY</small></h2>"
    if not d["entries"]:
        content += "<p>No dispatch recorded. Shadow outcomes above are simulations.</p>"
    else:
        content += table(
            [
                "Reference",
                "Symbol",
                "Dispatch UTC",
                "Status",
                "Signal close",
                "Bid",
                "Ask",
                "Side",
                "Size",
                "Risk USD",
            ],
            [
                [
                    e["ref"],
                    e["symbol"],
                    e["created"],
                    e["status"],
                    num(e["signal"]),
                    num(e["bid"]),
                    num(e["ask"]),
                    e["side"],
                    num(e["quantity"]),
                    num(e["risk"]),
                ]
                for e in d["entries"]
            ],
        )
    if d["fills"]:
        content += "<p>One row per reported execution. Positive entry slippage is adverse versus the dispatch touch. A missing fee is unknown.</p>"
        content += table(
            [
                "Reference",
                "Leg",
                "Execution time",
                "Quantity",
                "Actual price",
                "Commission + fees",
                "Currency",
                "Slippage bp",
            ],
            [
                [
                    f["ref"],
                    f["leg"],
                    f["time"],
                    num(f["qty"]),
                    num(f["price"]),
                    num(f["fee"]) if f["fee"] is not None else "Pending",
                    f["currency"],
                    num(f["slippage"]),
                ]
                for f in d["fills"]
            ],
        )
    if d["mappings"]:
        content += block(
            "Continuous futures → dated contracts",
            table(
                [
                    "Session",
                    "Series",
                    "Continuous ID",
                    "Dated contract",
                    "Dated ID",
                    "Expiry",
                    "Notice",
                    "Buffer days",
                    "Decision",
                ],
                [
                    [
                        m[k]
                        for k in (
                            "day",
                            "symbol",
                            "series",
                            "local",
                            "contract",
                            "expiry",
                            "notice",
                            "buffer",
                            "status",
                        )
                    ]
                    for m in d["mappings"]
                ],
            ),
            True,
        )
    return '<div class="dashboard">' + content + "</div>"
