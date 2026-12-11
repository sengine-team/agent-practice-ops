"""Deduplicate Codex hook failures using the pane and native event identities."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.codex_hook_evidence import session_id
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from agent_ops.codex_hook_screen import PaneSnapshot

_HISTORY = 120


def terminal_id(row: JsonObject) -> str:
    return field(row, "terminal_id") or field(row, "pane_id")


def _seen(row: JsonObject) -> list[str]:
    value = row.get("seen")
    return [item for item in value if isinstance(item, str)] if is_list(value) else []


def _event_key(item: JsonObject) -> str:
    return f"{item.get('turn')}:{item.get('id')}:{item.get('at')}"


def observe(
    row: JsonObject,
    previous: JsonObject,
    generation: str,
    evidence: list[JsonObject],
    snapshot: PaneSnapshot,
) -> JsonObject:
    errors = [*snapshot.errors, *(_event_key(item) for item in evidence)]
    history = _seen(previous)
    if all(item in history for item in errors):
        return previous
    process = snapshot.process
    if process is None:
        return previous
    if process != previous.get("process"):
        evidence = [item for item in evidence if _event_key(item) not in history]
        history = []
        previous = JsonObject()
    plugins = sorted({field(item, "plugin") for item in evidence})
    return JsonObject(
        terminal=terminal_id(row),
        process=process,
        session=session_id(row),
        generation=generation or previous.get("generation"),
        plugins=plugins or previous.get("plugins", []),
        evidence=evidence or previous.get("evidence", []),
        seen=list(dict.fromkeys([*history, *errors]))[-_HISTORY:],
    )


def new_incident(observed: JsonObject, previous: JsonObject) -> bool:
    return bool(observed) and any(
        observed.get(key) != previous.get(key)
        for key in ("process", "generation", "plugins", "session")
    )
