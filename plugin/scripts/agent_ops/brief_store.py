"""Brief store."""

from __future__ import annotations

import time
from dataclasses import fields, replace
from typing import TYPE_CHECKING

from agent_ops import brief_proposals, desk_hook, divisions
from agent_ops.brief_records import (
    Brief,
    BriefInput,
    brief_from_json,
    resolve_heartbeats,
)
from agent_ops.divisions_hierarchy import reserve_self_filed
from agent_ops.divisions_match import descendant_names

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

    from agent_ops.divisions import Division


def briefs_dir(state_dir: Path | None = None) -> Path:
    return (divisions.state_path() if state_dir is None else state_dir) / "briefs"


def division_file(division: str, state_dir: Path | None = None) -> Path:
    safe = division.replace("/", "_").strip() or "general"
    return briefs_dir(state_dir) / f"{safe}.json"


def read_briefs(path: Path) -> list[Brief]:
    read = (
        divisions.read_json_lines
        if path.suffix == ".jsonl"
        else divisions.read_json_list
    )
    return list(filter(None, map(brief_from_json, read(path))))


def read_briefs_for_write(path: Path) -> list[Brief]:
    """Read a live queue that will be saved back; raise rather than lose it."""
    rows = divisions.read_json_list_strict(path)
    return list(filter(None, map(brief_from_json, rows)))


_KNOWN = frozenset(item.name for item in fields(Brief))


def save_briefs(path: Path, items: Iterable[Brief]) -> None:
    """Replace a live queue under its lock, keeping what this version cannot read.

    Rows that do not decode are written back unchanged, and so are the unknown
    fields of the rows that do.
    """
    unread: list[dict[str, object]] = []
    extras: dict[str, dict[str, object]] = {}
    for row in divisions.read_json_list_strict(path):
        if (old := brief_from_json(row)) is None:
            unread.append(dict(row))
        else:
            extras[old.id] = {k: v for k, v in row.items() if k not in _KNOWN}
    rows = ({**extras.get(item.id, {}), **item.to_dict()} for item in items)
    divisions.write_json_list(path, [*unread, *rows])


def wake_brief(
    brief: Brief, *, state_dir: Path | None = None, force: bool = False
) -> str:
    """Wake the division desk for actionable briefs or an explicit request."""
    if not (force or brief.wakes_desk):
        return ""
    if state_dir is not None and state_dir != divisions.state_path():
        return ""
    return desk_hook.wake(brief.division, brief.wake_reason())


def _created(item: BriefInput, moment: float) -> Brief:
    if item.work not in ("", "action", "history") or (item.work and item.handoff_id):
        raise ValueError("Specify one of action, history or a handoff")
    if (item.work or item.handoff_id) and item.severity != "info":
        raise ValueError("Only info briefs accept work or handoff metadata")
    if item.key or item.source_division or item.backfill:
        brief_proposals.validate(item)
    return Brief(
        key=item.key,
        source_division=item.source_division,
        backfill=item.backfill,
        work=item.work,
        handoff_id=item.handoff_id,
        id=divisions.make_id("b", moment),
        division=item.division,
        title=item.title.strip(),
        summary=item.summary.strip(),
        severity=item.severity,
        created=moment,
        repo=item.repo.strip(),
        run_id=item.run_id.strip(),
    )


def _existing(
    created: Brief,
    existing: list[Brief],
    reuse_open: bool,
    merge_open: Callable[[Brief, Brief], Brief | None] | None,
) -> tuple[Brief, bool]:
    for brief in existing if reuse_open or merge_open else ():
        if brief == replace(created, id=brief.id, created=brief.created):
            return brief, True
        if (
            (brief.work, brief.handoff_id) == (created.work, created.handoff_id)
            and merge_open
            and (merged := merge_open(brief, created))
        ):
            existing.remove(brief)
            return merged, False
    return created, False


def add_brief(
    item: BriefInput,
    *,
    now: float | None = None,
    state_dir: Path | None = None,
    reuse_open: bool = False,
    merge_open: Callable[[Brief, Brief], Brief | None] | None = None,
) -> Brief:
    """File a brief, optionally reusing it or appending to its open thread."""
    created = _created(item, time.time() if now is None else now)
    target = division_file(item.division, state_dir)
    with divisions.file_lock(target):
        if created.key:
            existing, prior = brief_proposals.lookup(target, created)
            if prior is not None:
                return prior
        else:
            existing = read_briefs_for_write(target)
            created, reused = _existing(created, existing, reuse_open, merge_open)
            if reused:
                return created
            from agent_ops.brief_evidence import retire_ready_work

            existing = retire_ready_work(existing, created)
        if created.is_worker_result:
            existing = resolve_heartbeats(existing, created)
        reserve_self_filed(
            created.division,
            created.id,
            notify=item.notify,
            wakes=created.wakes_desk,
            state_dir=state_dir,
        )
        save_briefs(target, (*existing, created))
    if item.notify:
        _ = wake_brief(created, state_dir=state_dir)
    return created


def list_briefs(
    division: str | None = None,
    *,
    include_resolved: bool = False,
    include_archived: bool = False,
    divisions: Mapping[str, Division] | None = None,
    state_dir: Path | None = None,
) -> list[Brief]:
    """Return briefs across all divisions or one division (including children)."""
    folder = briefs_dir(state_dir)
    allowed = (
        None if division is None else set(descendant_names(division, divisions or {}))
    )
    paths = sorted(folder.glob("*.json"))
    if include_archived:
        paths.extend(sorted((folder.parent / "archive" / "briefs").glob("*.jsonl")))
    found = [
        brief
        for path in paths
        for brief in read_briefs(path)
        if (allowed is None or brief.division in allowed)
        and (include_resolved or brief.resolved is None)
    ]
    return sorted(found, key=lambda b: b.created, reverse=True)
