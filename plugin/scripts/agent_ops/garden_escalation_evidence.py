"""Persist and locate recipient-scoped Garden escalation evidence."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    divisions,
    garden_comms,
    garden_inbox,
    garden_loop_health,
    garden_report,
    garden_repos,
    garden_usage_signals_render,
    paths,
    runs,
    wake,
)
from agent_ops.division_ready_plan_units import FINDING_PREFIX
from agent_ops.garden_usage_signals import POLICY_PREFIX

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.garden_escalate import Entry
    from agent_ops.garden_host import ExecFn
    from agent_ops.garden_scan import GardenScope
    from agent_ops.garden_usage_signals import Report


def group_entries(div: str, entries: Sequence[Entry]) -> dict[str, list[Entry]]:
    """Group findings under recipients within the escalation target's scope."""
    loaded = divisions.load_divisions()
    allowed = garden_report.division_scope(loaded.get(div), loaded) or {div}
    grouped: dict[str, list[Entry]] = {div: []}
    for item in entries:
        owner = div
        if item.key.startswith(POLICY_PREFIX):
            owner = item.key.removeprefix(POLICY_PREFIX).partition("]")[0]
        if owner in allowed:
            grouped.setdefault(owner, []).append(item)
    return grouped


def _recipient_path(div: str, owner: str) -> Path:
    parent, child = (
        name.replace("%", "%25").replace("/", "%2F") for name in (div, owner)
    )
    return (
        paths.state_dir()
        / "garden"
        / "escalation-evidence"
        / f"from-{parent}"
        / f"{child}.md"
    )


def _markdown(owner: str, findings: Sequence[str]) -> str:
    return "\n".join(
        [
            f"# Garden escalation for {owner}",
            "",
            *(f"- {line}" for line in findings),
            "",
        ]
    )


def persist(
    div: str,
    report: Report,
    findings: Sequence[str],
    *,
    target_digest: Path,
    scan_division: str | None,
) -> Path:
    """Write recipient evidence and return the current target's digest path."""
    loaded = divisions.load_divisions()
    children = (garden_report.division_scope(loaded.get(div), loaded) or {div}) - {div}
    by_owner = report.findings()
    recipients = {
        owner: _recipient_path(div, owner) for owner in by_owner if owner in children
    }
    scan_target = (
        divisions.find_division(scan_division, loaded) if scan_division else None
    )
    scan_scope = garden_report.division_scope(scan_target, loaded)
    parent_evidence = (
        target_digest
        if scan_scope is None or div in scan_scope
        else _recipient_path(div, div)
    )
    recipients[div] = parent_evidence
    by_owner.setdefault(div, []).extend(
        line
        for line in findings
        if not line.startswith(POLICY_PREFIX)
        and garden_comms.finding_owner(line, line, div, loaded) == div
    )
    for owner, path in sorted(recipients.items()):
        runs.atomic_write(
            path,
            garden_usage_signals_render.append_markdown(
                _markdown(owner, by_owner[owner]), report.scoped({owner})
            ),
        )
    return parent_evidence


def handoff_digest(
    div: str, owner: str, parent_digest: Path, entries: Sequence[Entry]
) -> Path:
    if owner == div:
        return parent_digest
    path = _recipient_path(div, owner)
    if entries and not path.is_file():
        runs.atomic_write(path, _markdown(owner, [entry.text for entry in entries]))
    return path


# Lines a guardrail worker in the reporting division's repo cannot act on:
# - briefs, which already reached their division;
# - the nightly review, which flags knowledge-repo commits for the owner to revert;
# - a pane waiting on its owner's multiple-choice answer;
# - an unfinished interactive handoff, which records work for its session to resume;
# - Sprawl intake, already queued to its owner as a deduplicated handoff.
# The digest still shows each of them.
_SKIP_RE = re.compile(
    r"brief \[|stale brief \[|knowledge-nightly-review \("
    r"|herdr: blocked .* — owner question"
    r"|interactive: unfinished handoff "
    r"|.*: Sprawl intake for .*\(garden-sprawl-[0-9a-f]+\)$"
)


def skip_finding(line: str) -> bool:
    if line.startswith(FINDING_PREFIX) or _SKIP_RE.match(line):
        return True
    # Older digests can still contain findings from before the source filter.
    _, _, source = line.partition("] ")
    return line.startswith("handoff:") and wake.is_garden_escalation(
        source.partition(" ")[0]
    )


def review_owner(line: str) -> str:
    for prefix in (garden_repos.REPAIR_PREFIX, garden_loop_health.TURN_PREFIX):
        if line.startswith(prefix):
            return line.removeprefix(prefix).partition("] ")[0]
    return ""


def notifiable(line: str) -> bool:
    """Leave detector review and passive evidence out of daily wake digests."""
    return not line.startswith(
        (
            "brief [",
            "stale brief [",
            "Garden coverage:",
            "Proposed backlog — ",
            FINDING_PREFIX,
        )
    ) and not review_owner(line)


def daily_findings(findings: Sequence[str]) -> tuple[str, ...]:
    """Keep detector findings on their receipt-based escalation path."""
    return tuple(
        line
        for line in findings
        if not line.startswith(FINDING_PREFIX) and not review_owner(line)
    )


def collect_recurrence(
    scope: GardenScope,
    run: ExecFn,
    grouped: dict[str, list[str]],
    *,
    explicit: bool,
    native: dict[str, list[garden_loop_health.Turn]],
) -> tuple[list[str], list[str]]:
    """Return findings and passive coverage lines for the current digest."""
    reports = briefs.list_briefs(include_resolved=True, include_archived=True)
    findings, notes = garden_repos.scan_repairs(scope, run, reports, explicit=explicit)
    findings.extend(_scan_turn_outcomes(scope, reports, notes, native))
    window = f"Turn evidence from {scope.cutoff:g} to {scope.now:g} UTC epoch seconds"
    coverage = [
        window
        + "; sources: Codex completed turns and Garden turn evidence briefs. Unrecorded turns are unknown. Candidates are for review."
    ]
    for owner, lines in sorted(notes.items()):
        coverage.extend(f"[{owner}] {line}" for line in lines)
        grouped.setdefault(owner, []).extend(
            f"Garden coverage: {line}" for line in (window, *lines)
        )
    for line in findings:
        grouped.setdefault(review_owner(line), []).append(line)
    return findings, coverage


_ALL_ZERO_TURNS = (
    ": eligible=0, productive=0, no-op=0, thrash=0, excluded=0, "
    "no-op or thrash ratio=unknown"
)


def append_coverage(markdown: str, lines: Sequence[str]) -> str:
    """Append coverage, leaving out subjects that recorded no turns at all."""
    shown = [line for line in lines if not line.endswith(_ALL_ZERO_TURNS)]
    if hidden := len(lines) - len(shown):
        shown.append(f"{hidden:,} subject(s) with no recorded turns omitted.")
    return "\n".join(
        [
            markdown.rstrip(),
            "",
            "## Repair and turn coverage",
            "",
            *(f"- {line}" for line in shown),
            "",
        ]
    )


def _scan_turn_outcomes(
    scope: GardenScope,
    reports: Sequence[briefs.Brief],
    notes: dict[str, list[str]],
    native: dict[str, list[garden_loop_health.Turn]],
) -> list[str]:
    """Compare completed-turn evidence against the standing worker and desk inventory."""
    subjects = garden_inbox.worker_subjects(scope)
    for owner in set(scope.loaded) | {divisions.OVERSEE_DIVISION}:
        subjects[owner].add(owner)
    evidence = garden_loop_health.TurnEvidence(
        (scope.cutoff, scope.now), scope.allowed, subjects, native
    )
    return garden_loop_health.scan_turn_evidence(reports, evidence, notes)
