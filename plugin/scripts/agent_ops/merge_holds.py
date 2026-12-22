"""Structured merge hold store that integration refuses to merge past."""

from __future__ import annotations

import time
from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from agent_ops import divisions, owner_direct, retirement_config
from agent_ops._merge_hold_actor import releaser, retier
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
    retirement_evidence as retirement_evidence,
)
from agent_ops._merge_hold_store import (
    store_path as store_path,
)
from agent_ops.retirement_config import (
    RetirementExpectation as RetirementExpectation,
)
from agent_ops.retirement_config import (
    RetirementTable as RetirementTable,
)
from agent_ops.retirement_config import (
    retirement_table as retirement_table,
)
from agent_ops.runs import ENV_RUN_ID, SESSION_ENVS
from agent_ops.sidecars import require_orchestrator

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


# Set by agent harnesses that may give a shell no session ID.
_HARNESS_ENVS = (
    "CLAUDECODE",
    "CODEX_SANDBOX",
    "GROK_SESSION_ID",
    "GROK_CLI",
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_CONVERSATION_ID",
)


OWNER_ONLY_ENVS = (
    *SESSION_ENVS,
    *_HARNESS_ENVS,
    ENV_RUN_ID,
    "AGENT_RUNS_UNIT",
    "AGENT_OPS_DISPATCH_ID",
    "AGENT_RUNS_MODE",
    "AGENT_OPS_MODE",
)


_READY_WORK = "ready-work:"


def hold_division(key: str) -> str:
    """The division a ``ready-work:<division>:<id>`` hold key names, or ``""``."""
    if not key.startswith(_READY_WORK):
        return ""
    return key.removeprefix(_READY_WORK).partition(":")[0]


def is_pause_hold(key: str, reason: str) -> bool:
    """Whether a ready-work hold cites a pause as a reason."""
    return bool(hold_division(key)) and "pause" in reason.casefold()


def fenced(key: str) -> bool:
    ident = key.removeprefix("dispatch/")
    return retirement_config.is_fenced(ident, store_path(), read_store)


def require_pickup(key: str) -> None:
    if fenced(key):
        raise ValueError(f"{key} is fenced for permanent retirement")


def add_hold(hold: Hold, *, state_dir: Path | None = None) -> Hold:
    """Store a new hold or return the existing match for its filing key."""
    return _store_holds([hold], state_dir)[0]


def add_holds(holds: Sequence[Hold]) -> None:
    """Store a replacement's holds in one write."""
    _ = _store_holds(holds, None)


def _filing_key(hold: Hold) -> tuple[str | float | None, ...]:
    """Released pause holds and holds under another authority cannot satisfy a new pause."""
    key = hold.key, hold.reason, hold.source
    if is_pause_hold(hold.key, hold.reason):
        return *key, hold.authority, hold.released
    return key


def _store_holds(new: Sequence[Hold], state_dir: Path | None) -> list[Hold]:
    path = store_path(state_dir)
    with divisions.file_lock(path):
        holds = read_store(path)
        # The oldest row wins, and any open row wins over a released one.
        by_key = {_filing_key(h): h for h in reversed(holds)}
        by_key |= {_filing_key(h): h for h in reversed(holds) if h.released is None}
        original_count = len(by_key)
        stored = [by_key.setdefault(_filing_key(hold), hold) for hold in new]
        if len(by_key) != original_count:
            holds.extend(list(by_key.values())[original_count:])
            divisions.write_json_list(path, [asdict(h) for h in holds])
    return stored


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


def _retirement_required(hold: Hold) -> bool:
    return (
        fenced(hold.key)
        and hold.authority == "lead"
        and hold.reason.startswith("superseded by ")
    )


def release_refusal(
    hold: Hold,
    environ: Mapping[str, str],
    direction: owner_direct.OwnerDirection | None = None,
) -> str | None:
    """Why the caller may not release ``hold``, or None."""
    if hold.released is not None:
        return f"Hold {hold.id} was already released by {hold.released_by}."
    if _retirement_required(hold):
        return f"Hold {hold.id} requires verified retirement."
    return None if direction is not None else _role_refusal(hold, environ)


def _hint(environ: Mapping[str, str]) -> str:
    return owner_direct.hint(environ, divisions.standing_desk_reason)


def _role_refusal(hold: Hold, environ: Mapping[str, str]) -> str | None:
    if hold.authority == "lead":
        refused = require_orchestrator(environ)
        if refused is None:
            return None
        return f"Hold {hold.id}: {refused}.{_hint(environ)}"
    inside = [key for key in OWNER_ONLY_ENVS if environ.get(key, "").strip()]
    if not inside:
        return None
    return (
        f"Hold {hold.id} needs the owner. {', '.join(inside)} is set, so this "
        "shell belongs to an agent session or a run. Release it from a plain terminal."
        f"{_hint(environ)}"
    )


def retier_hold(
    ident: str, authority: Authority, reason: str, environ: Mapping[str, str]
) -> Hold | str:
    """Correct a mistaken tier: release the old record and file its replacement.

    Needs what releasing the current tier needs, without ``--owner-said``. The
    owner check reads environment variables, so it stops a session that keeps
    its harness markers, not one that unsets them (``env -u``).
    """
    return retier(
        (ident, authority, reason.strip()),
        releaser(environ, OWNER_ONLY_ENVS),
        lambda hold: release_refusal(hold, environ),
    )


def release_hold(
    ident: str,
    environ: Mapping[str, str],
    note: str = "",
    *,
    state_dir: Path | None = None,
    direction: owner_direct.OwnerDirection | None = None,
) -> Hold | str:
    """Release hold ``ident`` as the caller; the released hold or why not."""
    path = store_path(state_dir)
    with divisions.file_lock(path):
        holds = read_store(path)
        found = next((h for h in holds if h.id == ident), None)
        if found is None:
            return f"No merge hold {ident}."
        refused = release_refusal(found, environ, direction)
        if refused is not None:
            return refused
        actor, note = owner_direct.annotate(
            direction, releaser(environ, OWNER_ONLY_ENVS), note
        )
        done = released_hold(found, actor, note, time.time())
        write_hold(path, holds, done)
    owner_direct.record(direction, "hold release", ident)
    return done


def released_hold(hold: Hold, actor: str, note: str, now: float) -> Hold:
    return replace(hold, released=now, released_by=actor, release_note=note)


def write_hold(path: Path, holds: Sequence[Hold], updated: Hold) -> None:
    """Caller holds the write lock. Replace one row or append a new hold."""
    if updated.released is not None and any(
        h.id == updated.id and h.released is None and _retirement_required(h)
        for h in holds
    ):
        raise HoldStoreError("verified retirement required")
    rows = [updated if hold.id == updated.id else hold for hold in holds]
    if updated not in rows:
        rows.append(updated)
    divisions.write_json_list(path, [asdict(hold) for hold in rows])
