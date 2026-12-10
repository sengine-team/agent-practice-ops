"""Deterministic per-division brief store rolled up by ``agent-ops garden``."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops.brief_records import SEVERITIES as SEVERITIES
from agent_ops.brief_records import Brief as Brief
from agent_ops.brief_records import BriefInput as BriefInput
from agent_ops.brief_records import Severity as Severity
from agent_ops.brief_records import brief_from_json, stop_summary
from agent_ops.brief_records import parse_severity as parse_severity
from agent_ops.divisions import (
    Division,
    agent_name,
    file_lock,
    find_division,
    load_divisions,
    make_id,
    read_json_list,
    state_path,
    write_json_list,
)
from agent_ops.divisions_match import descendant_names
from agent_ops.sidecars import (
    readonly_dispatch_reason as readonly_dispatch_reason,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


def briefs_dir(state_dir: Path | None = None) -> Path:
    return (state_path() if state_dir is None else state_dir) / "briefs"


def leader_handoff(environ: Mapping[str, str]) -> Path:
    """Return the handoff path for the leader's configured division or oversee."""
    root = state_path().resolve() / "prompts"
    name = environ.get("AGENT_OPS_DIVISION") or environ.get("AGENT_RUNS_DIVISION", "")
    if not name:
        return root / "handoff-oversee.md"
    division = find_division(name, load_divisions())
    return root / f"handoff-{agent_name(division or name)}.md"


def _division_file(division: str, state_dir: Path | None = None) -> Path:
    safe = division.replace("/", "_").strip() or "general"
    return briefs_dir(state_dir) / f"{safe}.json"


def _read_briefs(path: Path) -> list[Brief]:
    return [
        item
        for raw in read_json_list(path)
        if (item := brief_from_json(raw)) is not None
    ]


def add_brief(
    item: BriefInput,
    *,
    now: float | None = None,
    state_dir: Path | None = None,
    reuse_open: bool = False,
) -> Brief:
    """File a brief, optionally reusing an identical open brief under the store lock."""
    moment = time.time() if now is None else now
    created = Brief(
        id=make_id("b", moment),
        division=item.division,
        title=item.title.strip(),
        summary=item.summary.strip(),
        severity=item.severity,
        created=moment,
        repo=item.repo.strip(),
        run_id=item.run_id.strip(),
    )
    target = _division_file(item.division, state_dir)
    with file_lock(target):
        existing = _read_briefs(target)
        for brief in existing if reuse_open else ():
            if brief == replace(created, id=brief.id, created=brief.created):
                return brief
        if created.is_worker_result:
            existing = [
                replace(brief, resolved=moment)
                if brief.run_id == created.run_id
                and not brief.is_worker_result
                and brief.resolved is None
                else brief
                for brief in existing
            ]
        write_json_list(target, [b.to_dict() for b in (*existing, created)])
    return created


def list_briefs(
    division: str | None = None,
    *,
    include_resolved: bool = False,
    divisions: Mapping[str, Division] | None = None,
    state_dir: Path | None = None,
) -> list[Brief]:
    """Return briefs across all divisions or one division (including children)."""
    folder = briefs_dir(state_dir)
    if not folder.is_dir():
        return []
    allowed: set[str] | None = None
    if division is not None:
        allowed = (
            set(descendant_names(division, divisions))
            if divisions is not None
            else {division}
        )
    found: list[Brief] = []
    for path in sorted(folder.glob("*.json")):
        for brief in _read_briefs(path):
            if allowed is not None and brief.division not in allowed:
                continue
            if not include_resolved and brief.resolved is not None:
                continue
            found.append(brief)
    found.sort(key=lambda b: b.created, reverse=True)
    return found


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
    with file_lock(target):
        existing = _read_briefs(target)
        if any(b.run_id == dispatch_id for b in existing):
            return None
        moment = time.time() if now is None else now
        repo = environ.get("AGENT_OPS_REPO", "").strip()
        created = Brief(
            id=make_id("b", moment),
            division=division,
            title=f"Dispatched worker ended a turn ({repo or dispatch_id})",
            summary=stop_summary(dispatch_id),
            severity="info",
            created=moment,
            repo=repo,
            run_id=dispatch_id,
        )
        existing.append(created)
        write_json_list(target, [b.to_dict() for b in existing])
        return created


def resolve_brief(brief_id: str, *, now: float | None = None) -> Brief | None:
    """Mark ``brief_id`` resolved in its division store and return it."""
    folder = briefs_dir()
    if not folder.is_dir():
        return None
    moment = time.time() if now is None else now
    for path in sorted(folder.glob("*.json")):
        with file_lock(path):
            items = _read_briefs(path)
            for idx, brief in enumerate(items):
                if brief.id != brief_id:
                    continue
                updated = Brief(
                    brief.id,
                    brief.division,
                    brief.title,
                    brief.summary,
                    brief.severity,
                    brief.created,
                    brief.repo,
                    brief.run_id,
                    resolved=moment,
                )
                items[idx] = updated
                write_json_list(path, [b.to_dict() for b in items])
                return updated
    return None
