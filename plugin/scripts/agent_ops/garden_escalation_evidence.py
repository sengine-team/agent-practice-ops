"""Persist and locate recipient-scoped Garden escalation evidence."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    garden_comms,
    garden_report,
    garden_usage_signals_render,
    paths,
    runs,
    wake,
)
from agent_ops.garden_usage_signals import POLICY_PREFIX

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.garden_escalate import Entry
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


def skip_finding(line: str) -> bool:
    if line.startswith(("brief [", "stale brief [")):
        return True
    # Older digests can still contain findings from before the source filter.
    _, _, source = line.partition("] ")
    return line.startswith("handoff:") and wake.is_garden_escalation(
        source.partition(" ")[0]
    )
