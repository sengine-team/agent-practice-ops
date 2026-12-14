"""Shared dirty and unmerged git checkout reporting routed to division leads.

``agent-ops clean`` reports the cwds of the worker panes it closes (scope
``panes``) and cleanup reports the worktrees it keeps (scope ``worktrees``). Both
file one deduped handoff and one matching blocker brief per owning division, and
``oversee`` only when no division owns the repo.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, dirty_format, dirty_inspect, divisions, handoffs

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.dirty_inspect import DivisionMap as DivisionMap

DirtyItem = dirty_inspect.DirtyItem
InspectHints = dirty_inspect.InspectHints
HANDOFF_TITLE = dirty_format.HANDOFF_TITLE
dirty_receipt = dirty_format.dirty_receipt
inspect_dirty_path = dirty_inspect.inspect_dirty_path
load_divisions = dirty_inspect.load_divisions
_TAG = "clean:dirty-"
_PATH_RE = re.compile(r"^- \[[^\]\n]*\] [^|\n]* \| (.+?) \| branch=", re.M)
type _Store = tuple[Path | None, float | None]


@dataclass(frozen=True)
class DivisionReport:
    """One division's deduped handoff and blocker brief from a sweep."""

    division: str
    handoff_id: str
    brief_id: str
    count: int


def probe_dirty(git: Runner, cwd: str) -> tuple[Path, str] | None:
    """Return ``(toplevel, porcelain)`` when ``cwd`` is a checkout with changes.

    A checkout whose status cannot be read counts as dirty; a non-repo is skipped.
    """
    path, ro = Path(cwd), dirty_format.read_only(git)
    if not cwd or not path.is_dir():
        return None
    top = ro(["-C", cwd, "rev-parse", "--show-toplevel"]).stdout.strip()
    if not top:
        real = path.resolve()
        in_repo = any((p / ".git").exists() for p in (real, *real.parents))
        return (real, dirty_format.STATUS_FAILED) if in_repo else None
    res = ro(["-C", top, "status", "--porcelain", "--untracked-files=normal"])
    porcelain = res.stdout if res.returncode == 0 else dirty_format.STATUS_FAILED
    return (Path(top).resolve(), porcelain) if porcelain.strip() else None


def _sync_brief(
    existing: Sequence[briefs.Brief],
    summary: str,
    target: tuple[str, str, str],
    store: _Store,
) -> briefs.Brief:
    (division, repo, tag), (state_dir, now) = target, store
    same = next((b for b in existing if b.summary == summary), None)
    for brief in existing:
        if same is None or brief.id != same.id:
            _ = briefs.resolve_brief(brief.id, now=now, state_dir=state_dir)
    item = briefs.BriefInput(division, HANDOFF_TITLE, summary, "blocker", repo, tag)
    return same or briefs.add_brief(item, now=now, state_dir=state_dir, reuse_open=True)


def _queue_handoff(
    item: handoffs.HandoffInput, receipt: str, store: _Store, *, requeue: bool
) -> handoffs.Handoff:
    state_dir, now = store
    queued = handoffs.add_handoff(item, now=now, receipt=receipt, state_dir=state_dir)
    if queued.done is None or not requeue:
        return queued
    again = f"{receipt}-{int(time.time() if now is None else now)}"
    return handoffs.add_handoff(item, now=now, receipt=again, state_dir=state_dir)


def _open_state(
    tag: str, full: bool, state_dir: Path | None
) -> tuple[set[str], dict[str, list[briefs.Brief]], set[str]]:
    """Paths other open dirty blockers cover, this full scope's own open briefs,
    and item lines of dirty blockers closed with evidence."""
    covered: set[str] = set()
    mine: dict[str, list[briefs.Brief]] = {}
    every = briefs.list_briefs(include_resolved=True, state_dir=state_dir)
    dirty = [b for b in every if b.severity == "blocker" and b.run_id.startswith(_TAG)]
    for b in (b for b in dirty if b.resolved is None):
        if full and b.run_id == tag:
            mine.setdefault(b.division, []).append(b)
        else:
            covered.update(m.group(1) for m in _PATH_RE.finditer(b.summary))
    return covered, mine, dirty_format.closed_lines(dirty, every)


def report_dirty_items(
    items: Sequence[DirtyItem],
    *,
    scope: str = "worktrees",
    state_dir: Path | None = None,
    dry_run: bool = False,
    now: float | None = None,
) -> tuple[DivisionReport, ...]:
    """Queue one deduped handoff and matching blocker brief per owning division.

    ``worktrees`` re-inspects every kept worktree, so it replaces and resolves its
    own briefs. ``panes`` sees only what it closes now: it resolves nothing and
    skips paths any open dirty blocker lists. Neither repeats the other's paths.
    Both skip an item whose exact line a resolved report listed when another brief
    cites that report's id as the evidence for closing it.
    """
    if dry_run:
        return ()
    tag, full, store = f"{_TAG}{scope}", scope == "worktrees", (state_dir, now)
    covered, mine, closed = _open_state(tag, full, state_dir)
    grouped: dict[str, list[DirtyItem]] = {}
    for item in items:
        if (
            item.worktree not in covered
            and dirty_format.format_item(item) not in closed
        ):
            div = item.division.strip() or divisions.OVERSEE_DIVISION
            grouped.setdefault(div, []).append(item)
    for brief in (b for d, bs in mine.items() if d not in grouped for b in bs):
        _ = briefs.resolve_brief(brief.id, now=now, state_dir=state_dir)
    reports: list[DivisionReport] = []
    for div, group in sorted(grouped.items()):
        summary = dirty_format.format_dirty_summary(group, scope=scope)
        repos = {x.repo for x in group if x.repo}
        repo = next(iter(repos)) if len(repos) == 1 else ""
        receipt = dirty_receipt(div, [x.worktree for x in group])
        h_in = handoffs.HandoffInput(div, HANDOFF_TITLE, summary, repo=repo)
        handoff = _queue_handoff(h_in, receipt, store, requeue=not full)
        brief = _sync_brief(mine.get(div, ()), summary, (div, repo, tag), store)
        reports.append(DivisionReport(div, handoff.id, brief.id, len(group)))
    return tuple(reports)
