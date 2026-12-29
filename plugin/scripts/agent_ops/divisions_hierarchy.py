"""Traverse parent-child relationships between divisions."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject
from agent_ops.sidecars import is_chat_session

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.divisions import Division

_OWN_LEAD_SKIP = ("AGENT_OPS_DISPATCH_ID", "AGENT_RUNS_UNIT", "AGENT_OPS_INTERACTIVE")


def child_divisions(
    name: str, divisions: Mapping[str, Division]
) -> tuple[Division, ...]:
    """Return direct child divisions whose ``parent`` is ``name``."""
    return tuple(div for div in divisions.values() if div.parent == name)


def descendant_names(name: str, divisions: Mapping[str, Division]) -> tuple[str, ...]:
    """Return ``name`` followed by all descendant division names (cycle-safe)."""
    seen: list[str] = [name]
    queue = [name]
    while queue:
        current = queue.pop(0)
        for child in child_divisions(current, divisions):
            if child.name not in seen:
                seen.append(child.name)
                queue.append(child.name)
    return tuple(seen)


def own_lead_filing(target: str, env: Mapping[str, str]) -> bool:
    """Return whether ``env`` is the standing lead filing to ``target``."""
    raw = env.get("AGENT_OPS_DIVISION") or env.get("AGENT_RUNS_DIVISION") or ""
    if not raw.strip() or any(env.get(key) for key in _OWN_LEAD_SKIP):
        return False
    loaded = divisions.load_divisions()
    caller = divisions.find_division(raw, loaded)
    recipient = divisions.find_division(target, loaded)
    return (caller.name if caller else raw.strip()) == (
        recipient.name if recipient else target
    )


def _self_filed_path(state_dir: Path | None = None) -> Path:
    root = divisions.state_path() if state_dir is None else state_dir
    return root / "brief-self-filed.json"


def mark_self_filed(brief_id: str, *, state_dir: Path | None = None) -> None:
    """Keep the latest own-lead ids in a small ring so lead echoes can be skipped.

    The marker only quiets an echo and its brief may already be saved, so a bad
    file is logged and left alone rather than raised.
    """
    path = _self_filed_path(state_dir)
    try:
        with divisions.file_lock(path):
            rows = [
                row
                for row in divisions.read_json_list_strict(path)
                if row.get("id") != brief_id
            ]
            rows.append(JsonObject(id=brief_id))
            divisions.write_json_list(path, rows[-200:])
    except divisions.StateReadError as exc:
        import logging

        logging.getLogger(__name__).error("%s", exc)


def is_self_filed(brief_id: str, *, state_dir: Path | None = None) -> bool:
    """Return whether ``brief_id`` was filed by its own division lead."""
    path = _self_filed_path(state_dir)
    return any(row.get("id") == brief_id for row in divisions.read_json_list(path))


def reserve_self_filed(
    division: str,
    brief_id: str,
    *,
    notify: bool,
    wakes: bool,
    state_dir: Path | None = None,
) -> None:
    """Mark a waking own-lead brief before it is stored."""
    env = os.environ
    if not notify or not wakes or is_chat_session(env):
        return
    if own_lead_filing(division, env):
        mark_self_filed(brief_id, state_dir=state_dir)
