"""Private, self-contained decision reports. No remote assets or market data uploads."""

from __future__ import annotations

import csv
import json
from dataclasses import asdict
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from .dashboard import panel
from .journal import clean as clean
from .research import NAMES

SIDE = {0: "—", 1: "Long", -1: "Short"}


def number(n, sign=True):
    return "—" if n is None else f"{n:+.3f}" if sign else f"{n:.3f}"


def heat(n):
    tone = "" if n is None else "pos" if n > 0 else "neg" if n < 0 else ""
    return f'<span class="{tone}">{number(n)}</span>'


def overview(r):
    return dict(
        symbol=r.instrument.symbol,
        asset=r.instrument.label,
        start=r.dates[r.start],
        split=r.dates[r.split],
        through=r.dates[-1],
        bars=len(r.dates) - r.start,
        seed_bars=r.start,
        warmup_inside_window=r.warmup,
        adjusted_ranges=r.adjusted,
        unresolved_paths=r.unresolved,
        close=r.close,
        atr=r.atr,
        ml_test=asdict(r.policy),
        buy_hold_price_return=r.benchmark,
        candidate=r.candidate.name if r.candidate else None,
        research_pass=r.approved,
        reasons=r.reasons,
        rules=[
            {
                **asdict(x),
                "rank_r": x.score,
                "required_probability": x.calibration.threshold() if x.calibration else None,
            }
            for x in r.rules
        ],
    )


def summary(r):
    candidate = r.candidate
    pick = f"{SIDE[candidate.side]} {candidate.name}" if candidate else "No qualifying signal"
    forecast = number(candidate.forecast) if candidate else "—"
    state = "PASS" if r.approved else "SKIP"
    return (
        f"{r.instrument.symbol:<8} {state:<5} {pick:<32} "
        f"model {forecast:>7}R   test {number(r.policy.ev):>7}R ({r.policy.n})"
    )


def curve(r):
    values = [0.0]
    for t in r.decisions:
        values.append(values[-1] + t.net)
    low, high = min(values), max(values)

    def y(v):
        return 12 + 96 * (high - v) / max(high - low, 1)

    points = " ".join(
        f"{i * 620 / max(1, len(values) - 1):.2f},{y(v):.2f}" for i, v in enumerate(values)
    )
    stroke = "#57dcc3" if values[-1] >= 0 else "#fd9580"
    return f"""<figure><figcaption>Selector · cumulative net R by closed test trade
    <b>{values[-1]:+.2f} R</b></figcaption>
    <svg viewBox="0 0 620 120" preserveAspectRatio="none" role="img"
    aria-label="Cumulative return of the test policy in units of risk">
    <path d="M0 {y(0)} H620" stroke="#718296" stroke-dasharray="3 5"/>
    <polyline points="{points}" stroke="{stroke}" vector-effect="non-scaling-stroke"
    stroke-width="2" fill="none"/></svg>
    <figcaption>Start at 0 R <span>Drawdown {number(r.policy.drawdown, False)} R</span></figcaption></figure>"""


def section(r, opened):
    ins = r.instrument
    p = r.policy
    status = "Pass" if r.approved else "Skip"
    s_class = "pos" if r.approved else "wait"
    ordered = sorted(
        r.rules,
        key=lambda x: (
            x is r.candidate,
            x.side != 0,
            x.score if x.score is not None else -999,
        ),
        reverse=True,
    )
    rows = []
    for row in ordered:
        tag = ' class="focus"' if row is r.candidate else ""
        rows.append(f"""<tr{tag}><td>{escape(row.name)}</td><td>{SIDE[row.side]}</td>
        <td>{heat(row.forecast)}</td><td>{number(row.penalty, False)}</td><td>{heat(row.score)}</td>
        <td>{row.train.n}</td><td>{heat(row.train.ev)}</td>
        <td>{row.test.n}</td><td>{heat(row.test.ev)}</td><td>{heat(row.test.stress)}</td>
        <td>{heat(row.same_side.ev)}</td>
        <td>{row.audit_n}</td><td>{number(row.brier, False)}</td></tr>""")
    candidate = r.candidate
    choice = f"{SIDE[candidate.side]} · {candidate.name}" if candidate else "No qualifying signal"
    panel = ""
    if candidate:
        side = candidate.same_side
        panel = f"""<p>Forecast for $100 of stop risk <strong>{candidate.forecast * 100:+.2f} USD</strong>.
        Same-side test EV {heat(side.ev)} R over {side.n} trades. This is a risk illustration.</p>"""
        cal = candidate.calibration
        if cal:
            panel += f"""<p>Same-side calibration · {cal.n} trades. Gross win probability
            {number(cal.probability, False)} must exceed {number(cal.threshold(), False)} including margin.
            W {number(cal.win_r, False)} R · L {number(cal.loss_r, False)} R · cost {number(cal.cost_r, False)} R.</p>"""
    reason = (
        " · ".join(map(escape, r.reasons))
        or "Research passed. Account, quote and size checks still apply."
    )
    return f"""<details {"open" if opened else ""}><summary>
        <div class="ticker"><b>{escape(ins.symbol)}</b><small>{ins.label}</small></div>
        <div class="choice">{escape(choice)}<small>Model EV {heat(candidate.forecast if candidate else None)} R</small></div>
        <div class="tested">{heat(p.ev)} R<small>{p.n} selector trades</small></div>
        <div class="{s_class}">{status.upper()}</div></summary>
        <section><div class="dates"><span>{r.dates[r.start]} &nbsp;–&nbsp; {r.dates[-1]}</span>
        <span>Test from {r.dates[r.split]}</span><span>{len(r.dates) - r.start:,} daily bars</span></div>
        <div class="grid"><div class="text"><h3>{escape(choice)}</h3>
        <p class="reason">{reason}</p>{panel}
        <p>Selector EV {heat(p.ev)} R per trade. At twice the costs {heat(p.stress)} R.
        Win rate {f"{p.win:.1%}" if p.win is not None else "—"}.
        Descriptive standard error {number(p.se, False)} R.</p></div>
        {curve(r)}</div>
        <div class="scroll"><table><thead><tr><th>Rule</th><th>Signal</th><th>Model R</th>
        <th>Fit n</th><th>Fit EV</th><th>Test n</th><th>Test EV</th><th>2× cost</th><th>Side EV</th><th>Audit n</th><th>Brier</th>
        </tr></thead><tbody>{"".join(rows)}</tbody></table></div>
        <p class="micro">Holdout buy &amp; hold price change {number(100 * r.benchmark if r.benchmark is not None else None)}%.
        Price change and strategy R use different units. Brier is the walk-forward probability error (lower is better).</p>
        <p class="note">{r.start} prior seed bars · {r.warmup} warm-up bars inside the window ·
        {r.adjusted} high/low ranges expanded to include the open or close · {r.unresolved} unfinished
        trades omitted across all rule paths and the selector. Modeled round trip {ins.bps:g} bp
        plus ${ins.fixed:g} per unit, {ins.costs.financing_bps_per_night:g} bp and ${ins.costs.roll_usd_per_night:g} per unit per overnight bar. Ticket floors apply at sizing.</p></section></details>"""


def render(results, errors, source, execution, stamp, dashboard=None):
    css = Path(__file__).with_name("report.css").read_text(encoding="utf-8")
    ordered = sorted(results, key=lambda r: (r.approved, r.candidate is not None), reverse=True)
    sections = "".join(section(r, i == 0) for i, r in enumerate(ordered))
    failed = "".join(
        f"<p><b>{escape(k)}</b> &nbsp; {escape(clean(str(v)))}</p>" for k, v in errors.items()
    )
    reviewed = len(results)
    approved = sum(r.approved for r in results)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1"><title>Atlas Paper · Decision report</title>
    <style>{css}</style></head>
    <body><main><header><span class="logo">◩ &nbsp; ATLAS <b>PAPER</b></span>
    <span>{escape(stamp)}</span></header>
    <div class="kicker">{escape(clean(source))}</div><h1>Decision report</h1>
    <div class="kpis"><div><strong>{reviewed}</strong> instruments tested</div>
    <div><strong>20</strong> rules per instrument</div><div><strong>{approved}</strong> research passes</div>
    <div><strong>{len(errors)}</strong> checks blocked</div></div>
    <pre>{escape(clean(execution))}</pre>{failed}
    {panel(dashboard)}
    <div class="labels"><div>Instrument</div><div>Current selection</div><div class="tested">Test EV</div><div>Research</div></div>
    {sections}
    <footer><h3>Reading the report</h3>
    <p>Open any instrument to see every rule. A dash means no estimate. The model learns from the first
    three years of the requested window. The final two years test the frozen selector on closed,
    non-overlapping trades within each instrument. The holdout also screens current picks.
    These are separate instrument tests. Combining the rows would double-count overlapping trades.</p>
    <p>1 R equals the entry-to-stop distance times size and point value, before fees.
    Test EV is mean net R per completed trade. Side EV uses only the rule's current direction.
    The forecast comes from a tree ensemble and can disagree with the test. A positive estimate can still lose money.</p>
    <p>Daily next-open fills are approximations. The test uses assumed carry and roll costs and omits dividends, borrow availability and unfilled orders. A stop executes first if a bar touches both exits.
    A full paper entry requires at least 200 extra seed bars. Experimental paper research only. Not financial advice.</p>
    </footer></main></body></html>"""


def write_reports(root: Path, results, errors, source, execution, dashboard=None):
    root.mkdir(exist_ok=True, parents=True)
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    data = {
        "created": stamp,
        "dashboard": dashboard,
        "source": clean(source),
        "execution": clean(execution),
        "instruments": [overview(r) for r in results],
        "errors": {k: clean(str(v)) for k, v in errors.items()},
    }
    files = [
        ("latest.json", json.dumps(data, indent=2, allow_nan=False)),
        ("latest.html", render(results, errors, source, execution, stamp, dashboard)),
    ]
    if dashboard and dashboard["state"].startswith("Paper"):
        files.extend([(name.replace("latest", "paper"), body) for name, body in files])
    for name, body in files:
        temp = root / (name + ".tmp")
        temp.write_text(body, encoding="utf-8")
        temp.replace(root / name)
    with (root / "trades.csv").open("w", encoding="utf-8", newline="") as file:
        w = csv.writer(file)
        w.writerow(
            [
                "instrument",
                "path",
                "rule",
                "side",
                "signal",
                "entry",
                "exit",
                "entry_price",
                "exit_price",
                "exit_reason",
                "gross_r",
                "cost_r",
                "net_r",
            ]
        )
        for r in results:
            for label, trades in [("fit", r.train), ("test", r.test), ("selector", r.decisions)]:
                for t in trades:
                    w.writerow(
                        [
                            r.instrument.symbol,
                            label,
                            NAMES[t.rule],
                            SIDE[t.side],
                            r.dates[t.signal],
                            r.dates[t.signal + 1],
                            r.dates[t.exit],
                            t.entry_price,
                            t.exit_price,
                            t.reason,
                            t.gross,
                            t.cost,
                            t.net,
                        ]
                    )
    return root / "latest.html"
