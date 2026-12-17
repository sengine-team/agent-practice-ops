"""Persist and locate recipient-scoped Garden escalation evidence."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions, garden_report, garden_usage_signals_render, paths, runs

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.garden_escalate import Entry
    from agent_ops.garden_usage_signals import Report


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


def persist(div: str, report: Report) -> None:
    """Write scoped usage reports for child divisions with policy findings."""
    loaded = divisions.load_divisions()
    children = (garden_report.division_scope(loaded.get(div), loaded) or {div}) - {div}
    for owner, findings in report.findings().items():
        if owner in children:
            runs.atomic_write(
                _recipient_path(div, owner),
                garden_usage_signals_render.append_markdown(
                    _markdown(owner, findings), report.scoped({owner})
                ),
            )


def handoff_digest(
    div: str, owner: str, parent_digest: Path, entries: Sequence[Entry]
) -> Path:
    if owner == div:
        return parent_digest
    path = _recipient_path(div, owner)
    if entries and not path.is_file():
        runs.atomic_write(path, _markdown(owner, [entry.text for entry in entries]))
    return path
