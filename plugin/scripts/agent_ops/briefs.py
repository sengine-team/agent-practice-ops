"""Deterministic per-division brief store rolled up by ``agent-ops garden``."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import desk_hook, divisions
from agent_ops.brief_records import SEVERITIES as SEVERITIES
from agent_ops.brief_records import Brief as Brief
from agent_ops.brief_records import BriefInput as BriefInput
from agent_ops.brief_records import Severity as Severity
from agent_ops.brief_records import brief_from_json, resolve_heartbeats, stop_summary
from agent_ops.brief_records import parse_severity as parse_severity
from agent_ops.divisions import file_lock as file_lock
from agent_ops.divisions import find_division as find_division
from agent_ops.divisions import load_divisions as load_divisions
from agent_ops.divisions_match import descendant_names
from agent_ops.sidecars import (
    readonly_dispatch_reason as readonly_dispatch_reason,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.divisions import Division


def briefs_dir(state_dir: Path | None = None) -> Path:
    return (divisions.state_path() if state_dir is None else state_dir) / "briefs"


def _division_file(division: str, state_dir: Path | None = None) -> Path:
    safe = division.replace("/", "_").strip() or "general"
    return briefs_dir(state_dir) / f"{safe}.json"


def _read_briefs(path: Path) -> list[Brief]:
    rows = (
        divisions.read_json_lines(path)
        if path.suffix == ".jsonl"
        else divisions.read_json_list(path)
    )
    return [item for raw in rows if (item := brief_from_json(raw))]


def wake_brief(brief: Brief, *, state_dir: Path | None = None) -> str:
    """Wake the brief's division desk and queue its inbox notice."""
    if state_dir not in (None, divisions.state_path()):
        return ""
    return desk_hook.wake(brief.division, brief.wake_reason())


def add_brief(
    item: BriefInput,
    *,
    now: float | None = None,
    state_dir: Path | None = None,
    reuse_open: bool = False,
    merge_open: Callable[[Brief, Brief], Brief | None] | None = None,
    notify: bool = True,
) -> Brief:
    """File a brief, optionally reusing it or appending to its open thread."""
    moment = time.time() if now is None else now
    created = Brief(
        id=divisions.make_id("b", moment),
        division=item.division,
        title=item.title.strip(),
        summary=item.summary.strip(),
        severity=item.severity,
        created=moment,
        repo=item.repo.strip(),
        run_id=item.run_id.strip(),
    )
    target = _division_file(item.division, state_dir)
    with divisions.file_lock(target):
        existing = _read_briefs(target)
        for brief in existing if reuse_open or merge_open else ():
            if brief == replace(created, id=brief.id, created=brief.created):
                return brief
            if merge_open and (merged := merge_open(brief, created)) is not None:
                existing.remove(brief)
                created = merged
                break
        if created.is_worker_result:
            existing = resolve_heartbeats(existing, created)
        divisions.write_json_list(target, [b.to_dict() for b in (*existing, created)])
    if notify and created.wakes_desk:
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
        for brief in _read_briefs(path)
        if (allowed is None or brief.division in allowed)
        and (include_resolved or brief.resolved is None)
    ]
    return sorted(found, key=lambda b: b.created, reverse=True)


def find_info_brief(key: str, division: str | None) -> Brief | None:
    found = list_briefs(division, include_resolved=True)
    return next((b for b in found if (b.id, b.severity) == (key, "info")), None)


def auto_brief_on_stop(
    environ: Mapping[str, str], *, now: float | None = None
) -> Brief | None:
    """File an idempotent notice when a dispatch ends a turn without a result."""
    dispatch_id = environ.get("AGENT_OPS_DISPATCH_ID", "").strip()
    division = (
        environ.get("AGENT_OPS_DIVISION", "").strip()
        or environ.get("AGENT_RUNS_DIVISION", "").strip()
    )
    if not dispatch_id or not division:
        return None
    target = _division_file(division)
    with divisions.file_lock(target):
        existing = _read_briefs(target)
        if any(b.run_id == dispatch_id for b in existing):
            return None
        moment = time.time() if now is None else now
        repo = environ.get("AGENT_OPS_REPO", "").strip()
        created = Brief(
            id=divisions.make_id("b", moment),
            division=division,
            title=f"Dispatched worker ended a turn ({repo or dispatch_id})",
            summary=stop_summary(dispatch_id),
            severity="info",
            created=moment,
            repo=repo,
            run_id=dispatch_id,
        )
        divisions.write_json_list(target, [b.to_dict() for b in (*existing, created)])
    _ = wake_brief(created)
    return created


def resolve_brief(
    brief_id: str, *, now: float | None = None, state_dir: Path | None = None
) -> Brief | None:
    """Mark ``brief_id`` resolved in its division store and return it."""
    folder = briefs_dir(state_dir)
    if not folder.is_dir():
        return None
    moment = time.time() if now is None else now
    for path in sorted(folder.glob("*.json")):
        with divisions.file_lock(path):
            items = _read_briefs(path)
            for idx, brief in enumerate(items):
                if brief.id != brief_id:
                    continue
                updated = replace(brief, resolved=moment)
                items[idx] = updated
                divisions.write_json_list(path, [b.to_dict() for b in items])
                return updated
    return None
