"""Join native Claude Agent/Task calls with their child traces."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from typing import TYPE_CHECKING, NamedTuple

from agent_ops.garden_usage_signals import Child, Window, identifier
from agent_ops.garden_usage_signals_prompts import loads
from agent_ops.usage_event_fields import claude_spawn_result
from agent_ops.usage_events import group_claude_spawns
from agent_ops.usage_events_io import claude_child_path, claude_child_records

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.garden_usage_signals import Load
    from agent_ops.usage_events import ClaudeSpawn


class _Link(NamedTuple):
    agent: str
    resolved: str
    provenance: str


def _links(records: Sequence[Mapping[str, object]]) -> dict[str, set[_Link]]:
    result: dict[str, set[_Link]] = defaultdict(set)
    for record in records:
        if pair := claude_spawn_result(record):
            call_id, native = pair
            result[call_id].add(
                _Link(
                    identifier(native.get("agentId")),
                    identifier(native.get("resolvedModel")),
                    "tool result" if native.get("modelSource") == "inherit" else "",
                )
            )
    return result


def _child(
    parent: Path,
    spawn: ClaudeSpawn,
    links: set[_Link],
    window: Window,
    *,
    partial: bool,
) -> tuple[Child, list[Mapping[str, object]]]:
    link = next(iter(links)) if len(links) == 1 else _Link("", "", "")
    child = (
        claude_child_path(parent, link.agent) if not partial and spawn.call_id else None
    )
    models, records, incomplete = (
        claude_child_records(child) if child else ((), [], True)
    )
    evidence = _ChildEvidence(link, tuple(filter(identifier, models)), incomplete)
    return _classify_child(spawn, evidence, Window.timestamp(spawn.timestamp)), records


def children(
    parent: Path,
    records: Sequence[Mapping[str, object]],
    window: Window,
    *,
    partial: bool,
    prompt_files: set[str],
) -> tuple[tuple[Child, ...], list[Load]]:
    links = _links(records)
    spawns = group_claude_spawns(records)
    children: dict[str, Child] = {}
    loaded: list[Load] = []
    reads_left = 8
    for key, duplicates in spawns.items():
        eligible = [spawn for spawn in duplicates if window.eligible(spawn.timestamp)]
        if not eligible:
            continue
        options = links.get(key, set())
        ambiguous = len(duplicates) > 1 or len(options) > 1
        read = not partial and not ambiguous and reads_left > 0 and bool(options)
        reads_left -= int(read)
        child, rows = _child(
            parent,
            eligible[0],
            options,
            window,
            partial=not read,
        )
        loaded.extend(loads(rows, window, prompt_files))
        identity = child.agent_id or key
        previous = children.get(identity)
        if ambiguous or (previous is not None and previous != child):
            child = replace(child, status="conflict")
        children[identity] = child
    return tuple(children.values()), loaded


class _ChildEvidence(NamedTuple):
    link: _Link
    models: tuple[str, ...]
    partial: bool


def _model_conflict(left: str, right: str) -> bool:
    if not left or not right or left == right:
        return False
    aliases = ("opus", "sonnet", "haiku")
    if right in aliases:
        left, right = right, left
    return left not in aliases or not right.startswith(f"claude-{left}-")


def _selection(
    requested: str,
    parent: str,
    evidence: _ChildEvidence,
    observed: str,
) -> str:
    inherits = bool(evidence.link.provenance)
    override = bool(requested and requested != "inherit")
    expected = requested if override else ""
    if inherits:
        expected = parent
    actual = observed or evidence.link.resolved
    if len(evidence.models) > 1 or (inherits and override):
        return "conflict"
    if _model_conflict(evidence.link.resolved, observed) or _model_conflict(
        expected, actual
    ):
        return "conflict"
    if evidence.partial or not observed:
        return "unknown"
    if override:
        return "override"
    if parent == observed:
        return "verified" if inherits else "candidate"
    return "unknown"


def _classify_child(
    spawn: ClaudeSpawn, evidence: _ChildEvidence, stamp: float | None
) -> Child:
    link, models, partial = evidence
    requested, parent = identifier(spawn.requested), identifier(spawn.parent)
    observed = models[0] if len(models) == 1 else ""
    status = _selection(requested, parent, evidence, observed)
    if stamp is None and status != "conflict":
        status = "unknown"
    return Child(
        identifier(spawn.call_id),
        link.agent,
        identifier(spawn.role),
        stamp,
        requested,
        parent,
        link.resolved,
        observed,
        models,
        partial,
        link.provenance,
        status,
    )
