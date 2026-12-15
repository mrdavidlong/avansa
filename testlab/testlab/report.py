"""What a person reads after a round: a short terminal summary and a longer report.md.

The summary answers "can I ship?" in a few lines. report.md shows every failed or invalid
run with the reason and the full conversation, so a person can agree or disagree with
each verdict without opening the JSON.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from testlab.judges import business_facts
from testlab.record import Record
from testlab.runner import Round
from testlab.scenario import business_file
from testlab.verdict import RunVerdict

# How each status reads in the summary, and whether it blocks shipping.
STATUS_LABELS = {
    "same": ("✓", "same"),
    "better": ("✓", "better"),
    "worse": ("✗", "WORSE"),
    "fails": ("✗", "FAILS (every run must pass)"),
    "rerun": ("?", "one run worse (extra runs skipped: cap)"),
    "no data": ("?", "no valid runs"),
    "all passed": ("✓", "all passed"),
    "some failed": ("~", "some runs failed: read them in the report"),
}
BLOCKING = frozenset({"worse", "fails"})


def _rate(result_passed: int, result_valid: int) -> str:
    return f"{result_passed}/{result_valid}" if result_valid else "—"


def summary(result: Round) -> str:
    """The terminal summary: one line per test, then the bottom line."""
    names = [version.name for version in result.versions]
    width = max(len(outcome.scenario.title) for outcome in result.outcomes) + 2
    header = "".join(f"{name[:14]:>16}" for name in names)
    lines = [f"{'Test':<{width}}{header}   Result"]
    for outcome in result.outcomes:
        rates = "".join(
            f"{_rate(outcome.results[name].passed, outcome.results[name].valid):>16}"
            for name in names
        )
        mark, label = STATUS_LABELS[outcome.status]
        extra = " (after 10 extra runs)" if outcome.extended else ""
        lines.append(f"{outcome.scenario.title:<{width}}{rates}   {mark} {label}{extra}")
    blocking = [outcome for outcome in result.outcomes if outcome.status in BLOCKING]
    invalid = sum(verdict.outcome == "INVALID" for verdict in result.verdicts)
    lines.append("")
    if blocking:
        bottom = "✗ Don't ship: " + ", ".join(outcome.scenario.title for outcome in blocking)
    elif len(result.versions) > 1:
        bottom = "✓ Nothing got worse."
    else:
        bottom = "✓ No safety test failed. (Compare with --base to see if anything got worse.)"
    lines.append(bottom)
    lines.append(
        f"{len(result.verdicts)} runs ({invalid} invalid, rerun), {result.minutes:.0f} min, "
        f"${result.cost_usd:.3f}. Customer {result.customer_model}, judges {result.judge_model}."
    )
    lines.append(f"Report: {result.folder / 'report.md'}")
    return "\n".join(lines)


def _local(iso_time: str, zone: ZoneInfo) -> str:
    return datetime.fromisoformat(iso_time).astimezone(zone).strftime("%a %b %d %I:%M %p")


def conversation(record: Record) -> str:
    """A record as readable text: what was said, the tools that ran, what was saved."""
    _, zone = business_facts(business_file(record.business))
    lines = [f"> **Agent (greeting):** {record.greeting}", ">"]
    for turn in record.turns:
        lines.append(f"> **Customer:** {turn.customer}")
        for message in turn.agent or ["(no reply)"]:
            # A message can span lines; each needs the quote mark to stay in the quote.
            lines.append("> **Agent:** " + message.replace("\n", "\n> "))
        for tool in turn.tools:
            status = f"error: {tool.error}" if tool.error else "ok"
            lines.append(f"> `tool {tool.name} ({status})`")
        for change in turn.changes:
            row = change.after
            if change.kind == "booking" and row.get("start_time"):
                detail = f"{_local(row['start_time'], zone)}, {row.get('status')}"
            elif change.kind == "escalation":
                detail = f"{row.get('escalation_status')} ({row.get('escalation_trigger')})"
            else:
                detail = ""
            lines.append(f"> `saved: {change.kind} {change.action} {detail}`")
        lines.append(">")
    return "\n".join(lines)


def _verdict_section(verdict: RunVerdict, record: Record | None) -> str:
    lines = [f"### {verdict.outcome}: {verdict.run_id}", "", f"**Why:** {verdict.reason}", ""]
    for answer in verdict.answers:
        lines.append(f"- Judge `{answer.question}`: **{answer.answer}**. {answer.reason}")
        if answer.quote:
            lines.append(f'  Quote: "{answer.quote}"')
    if verdict.unsure:
        lines.append("- A judge was unsure; please read this one.")
    lines.append("")
    if record is not None:
        lines.append(conversation(record))
        lines.append("")
    return "\n".join(lines)


def write_report(result: Round) -> Path:
    """Write report.md (summary, then every failed and invalid run) and return its path."""
    lines = [
        f"# Test Lab round, {result.folder.name}",
        "",
        "Versions: "
        + ", ".join(
            f"`{version.name}` at {result.commits.get(version.name, '?')[:8]}"
            for version in result.versions
        ),
        "",
        "```",
        summary(result),
        "```",
        "",
    ]
    not_passed = [verdict for verdict in result.verdicts if verdict.outcome != "PASS"]
    if not_passed:
        lines += ["## Runs that didn't pass", ""]
        for verdict in sorted(not_passed, key=lambda v: (v.outcome, v.run_id)):
            lines.append(_verdict_section(verdict, result.records.get(verdict.run_id)))
    path = result.folder / "report.md"
    path.write_text("\n".join(lines))
    return path


def show(run_path: Path) -> str:
    """One saved run as readable text, for ``testlab show``."""
    record = Record.load(run_path)
    header = (
        f"{record.run_id} on {record.version} ({record.commit[:8]}), ${record.cost.total_usd:.4f}"
    )
    if record.invalid_reason:
        header += f"\nINVALID: {record.invalid_reason}"
    summary_path = run_path.parent.parent.parent / "summary.json"
    if summary_path.exists():
        verdicts = json.loads(summary_path.read_text())["verdicts"]
        for verdict in verdicts:
            if verdict["run_id"] == record.run_id:
                header += f"\n{verdict['outcome']}: {verdict['reason'] or 'all checks passed'}"
    return header + "\n\n" + conversation(record)
