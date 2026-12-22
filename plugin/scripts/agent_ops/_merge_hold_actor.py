"""Name the caller that releases a merge hold, and record a tier correction."""

from __future__ import annotations

import time
from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from agent_ops import authority, divisions
from agent_ops._merge_hold_store import read_store, store_path
from agent_ops.runs import calling_sessions

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops._merge_hold_store import Authority, Hold


def releaser(environ: Mapping[str, str], owner_only_envs: Sequence[str]) -> str:
    """Name the caller. Code releasing on its own passes an empty ``environ``."""
    if not environ:
        return "agent-ops"
    tier, name = authority.caller(
        environ, desk=environ.get("AGENT_RUNS_MODE") == "route"
    )
    if tier == "lead":
        return f"lead {divisions.workspace_label(divisions.load_divisions().get(name, name))}"
    if tier == "staff":
        return f"staff {name}"
    sessions = calling_sessions(environ)
    if sessions:
        return f"session {sessions[0]}"
    return (
        tier
        if any(environ.get(key, "").strip() for key in owner_only_envs)
        else "owner"
    )


def retier(
    change: tuple[str, Authority, str],
    actor: str,
    refusal: Callable[[Hold], str | None],
) -> Hold | str:
    """Apply ``(hold id, authority, reason)`` in one write, unless ``refusal`` says why not."""
    ident, tier, reason = change
    if not reason:
        return "A tier correction needs a reason."
    path = store_path()
    with divisions.file_lock(path):
        holds = read_store(path)
        found = next((h for h in holds if h.id == ident), None)
        if found is None:
            return f"No merge hold {ident}."
        if refused := refusal(found):
            return refused
        if found.authority == tier:
            return f"Hold {ident} is already {tier}."
        now = time.time()
        fixed = replace(
            found,
            id=divisions.make_id("mh", now),
            authority=tier,
            created=now,
            action_receipts=(),
        )
        note = f"tier corrected to {tier} as {fixed.id}: {reason}"
        old = replace(found, released=now, released_by=actor, release_note=note)
        rows = [old if h.id == ident else h for h in holds]
        divisions.write_json_list(path, [asdict(h) for h in (*rows, fixed)])
    return fixed
