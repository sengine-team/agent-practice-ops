"""Persist and locate recipient-scoped Garden escalation evidence."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions, garden_report, garden_usage_signals_render, paths, runs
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


def persist(div: str, report: Report, *, include_target: bool) -> None:
    """Write usage evidence for recipients of an escalation."""
    loaded = divisions.load_divisions()
    children = (garden_report.division_scope(loaded.get(div), loaded) or {div}) - {div}
    findings = report.findings()
    recipients = set(findings) & children
    if include_target:
        recipients.add(div)
    for owner in sorted(recipients):
        runs.atomic_write(
            _recipient_path(div, owner),
            garden_usage_signals_render.append_markdown(
                _markdown(owner, findings.get(owner, ())), report.scoped({owner})
            ),
        )


def handoff_digest(
    div: str, owner: str, parent_digest: Path | None, entries: Sequence[Entry]
) -> Path:
    if owner == div and parent_digest is not None:
        return parent_digest
    path = _recipient_path(div, owner)
    if entries and not path.is_file():
        runs.atomic_write(path, _markdown(owner, [entry.text for entry in entries]))
    return path
