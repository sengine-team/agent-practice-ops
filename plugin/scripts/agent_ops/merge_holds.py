"""Structured merge hold store that integration refuses to merge past."""

from __future__ import annotations

import time
from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from agent_ops import authority, divisions
from agent_ops._merge_hold_store import (
    AUTHORITIES as AUTHORITIES,
)
from agent_ops._merge_hold_store import (
    Authority as Authority,
)
from agent_ops._merge_hold_store import (
    Hold as Hold,
)
from agent_ops._merge_hold_store import (
    HoldStoreError as HoldStoreError,
)
from agent_ops._merge_hold_store import (
    hold_lock as hold_lock,
)
from agent_ops._merge_hold_store import (
    load_holds as load_holds,
)
from agent_ops._merge_hold_store import (
    read_store as read_store,
)
from agent_ops._merge_hold_store import (
    store_path as store_path,
)
from agent_ops.runs import ENV_RUN_ID, SESSION_ENVS, calling_sessions
from agent_ops.sidecars import require_orchestrator

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


OWNER_ONLY_ENVS = (
    *SESSION_ENVS,
    ENV_RUN_ID,
    "AGENT_RUNS_UNIT",
    "AGENT_OPS_DISPATCH_ID",
    "AGENT_RUNS_MODE",
    "AGENT_OPS_MODE",
)


def add_hold(hold: Hold, *, state_dir: Path | None = None) -> Hold:
    """Store ``hold`` unless one with its key, reason and source exists; return the stored one."""
    path = store_path(state_dir)
    with divisions.file_lock(path):
        holds = read_store(path)
        same = (hold.key, hold.reason, hold.source)
        found = next((h for h in holds if (h.key, h.reason, h.source) == same), None)
        if found is not None:
            return found
        divisions.write_json_list(path, [asdict(h) for h in (*holds, hold)])
    return hold


def new_hold(
    key: str,
    reason: str,
    authority: Authority,
    *,
    source: str = "cli",
    detail: str = "",
) -> Hold:
    now = time.time()
    ident = divisions.make_id("mh", now)
    return Hold(ident, key, reason, authority, now, source, detail)


def release_refusal(hold: Hold, environ: Mapping[str, str]) -> str | None:
    """Why the caller may not release ``hold``, or None."""
    if hold.released is not None:
        return f"Hold {hold.id} was already released by {hold.released_by}."
    if hold.authority == "lead":
        refused = require_orchestrator(environ)
        return None if refused is None else f"Hold {hold.id}: {refused}."
    inside = [key for key in OWNER_ONLY_ENVS if environ.get(key, "").strip()]
    if not inside:
        return None
    return (
        f"Hold {hold.id} needs the owner. {', '.join(inside)} is set, so this "
        "shell belongs to an agent session or a run. Release it from a plain terminal."
    )


def release_hold(
    ident: str,
    environ: Mapping[str, str],
    note: str = "",
    *,
    state_dir: Path | None = None,
) -> Hold | str:
    """Release hold ``ident`` as the caller; the released hold or why not."""
    path = store_path(state_dir)
    with divisions.file_lock(path):
        holds = read_store(path)
        found = next((h for h in holds if h.id == ident), None)
        if found is None:
            return f"No merge hold {ident}."
        refused = release_refusal(found, environ)
        if refused is not None:
            return refused
        done = released_hold(found, _releaser(environ), note, time.time())
        write_hold(path, holds, done)
    return done


def released_hold(hold: Hold, actor: str, note: str, now: float) -> Hold:
    return replace(hold, released=now, released_by=actor, release_note=note)


def write_hold(path: Path, holds: Sequence[Hold], updated: Hold) -> None:
    """Caller holds the write lock. Replace one row or append a new hold."""
    rows = [updated if hold.id == updated.id else hold for hold in holds]
    if updated not in rows:
        rows.append(updated)
    divisions.write_json_list(path, [asdict(hold) for hold in rows])


def dashboard_commit(path: Path, hold: Hold, receipt: dict[str, object]) -> None:
    holds = read_store(path)
    if hold.released is None and any(existing.id == hold.id for existing in holds):
        raise OSError("new hold ID collides with an existing hold")
    write_hold(
        path,
        holds,
        replace(hold, action_receipts=(*hold.action_receipts, receipt)),
    )


def _releaser(environ: Mapping[str, str]) -> str:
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
        if any(environ.get(key, "").strip() for key in OWNER_ONLY_ENVS)
        else "owner"
    )
