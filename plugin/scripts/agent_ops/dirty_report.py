"""Shared dirty and unmerged git checkout reporting routed to division leads."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import briefs, dirty_format, dirty_inspect, divisions, handoffs

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.dirty_inspect import DivisionMap as DivisionMap

DirtyItem = dirty_inspect.DirtyItem
InspectHints = dirty_inspect.InspectHints
HANDOFF_TITLE = dirty_format.HANDOFF_TITLE
dirty_receipt = dirty_format.dirty_receipt
format_dirty_summary = dirty_format.format_dirty_summary
inspect_dirty_path = dirty_inspect.inspect_dirty_path
load_divisions = dirty_inspect.load_divisions
summarize_status = dirty_format.summarize_status

_OVERSEE = divisions.OVERSEE_DIVISION


@dataclass(frozen=True)
class DivisionReport:
    """One division's deduped handoff and blocker brief from a cleanup sweep."""

    division: str
    receipt: str
    handoff_id: str
    brief_id: str
    count: int


def _group_by_division(items: Sequence[DirtyItem]) -> dict[str, list[DirtyItem]]:
    grouped: dict[str, list[DirtyItem]] = {}
    for item in items:
        owner = item.division.strip() or _OVERSEE
        grouped.setdefault(owner, []).append(item)
    return grouped


def _sync_division_brief(
    existing: Sequence[briefs.Brief],
    summary: str,
    target: tuple[str, str, str],
    store: tuple[Path | None, float | None],
) -> briefs.Brief:
    division, repo, tag = target
    state_dir, now = store
    same = next(
        (b for b in existing if b.title == HANDOFF_TITLE and b.summary == summary),
        None,
    )
    for brief in existing:
        if same is None or brief.id != same.id:
            _ = briefs.resolve_brief(brief.id, now=now, state_dir=state_dir)
    return same or briefs.add_brief(
        briefs.BriefInput(
            division,
            HANDOFF_TITLE,
            summary,
            severity="blocker",
            repo=repo,
            run_id=tag,
        ),
        now=now,
        state_dir=state_dir,
        reuse_open=True,
    )


def _open_by_division(
    tag: str, state_dir: Path | None
) -> dict[str, list[briefs.Brief]]:
    by_div: dict[str, list[briefs.Brief]] = {}
    for brief in briefs.list_briefs(state_dir=state_dir):
        if brief.severity == "blocker" and brief.run_id == tag:
            by_div.setdefault(brief.division, []).append(brief)
    return by_div


def report_dirty_items(
    items: Sequence[DirtyItem],
    *,
    scope: str = "worktrees",
    state_dir: Path | None = None,
    dry_run: bool = False,
    now: float | None = None,
) -> tuple[DivisionReport, ...]:
    """Queue one deduped handoff and matching blocker brief per owning division."""
    if dry_run:
        return ()
    tag = f"clean:dirty-{scope}"
    grouped = _group_by_division(items)
    open_briefs = _open_by_division(tag, state_dir)
    for div, stale in open_briefs.items():
        if div not in grouped:
            for brief in stale:
                _ = briefs.resolve_brief(brief.id, now=now, state_dir=state_dir)
    reports: list[DivisionReport] = []
    for div in sorted(grouped):
        div_items = grouped[div]
        summary = format_dirty_summary(div_items, scope=scope)
        repos = {x.repo for x in div_items if x.repo}
        repo = next(iter(repos)) if len(repos) == 1 else ""
        receipt = dirty_receipt(div, [x.worktree for x in div_items])
        handoff = handoffs.add_handoff(
            handoffs.HandoffInput(div, HANDOFF_TITLE, summary, repo=repo),
            now=now,
            receipt=receipt,
            state_dir=state_dir,
        )
        brief = _sync_division_brief(
            open_briefs.get(div, ()),
            summary,
            (div, repo, tag),
            (state_dir, now),
        )
        reports.append(
            DivisionReport(div, receipt, handoff.id, brief.id, len(div_items))
        )
    return tuple(reports)
