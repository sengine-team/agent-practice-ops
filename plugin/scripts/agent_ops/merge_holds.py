"""The merge hold store: structured holds that integration refuses to merge past.

A hold is keyed by a dispatch id, a run id or a branch name. It names its
reason and the authority that may release it: ``owner`` (only from a plain
terminal, outside any agent session) or ``lead`` (any orchestrator session,
never a worker). Releasing records who released it and when; a released hold
stays in ``merge-holds.json`` so the same request never opens again.

Holds come from these commands and checks:

- ``agent-ops hold add`` or ``agent-ops dispatch --hold``.
- A ``hold: <reason>`` line in a worker brief for the key, parsed when
  integration next looks at it. ``hold: owner-review`` needs the owner.
- A diff that touches a repo path that a live symlink under the config home
  (``~/.config``) points into. That opens an owner ``live-config`` hold,
  because merging would put the change live before install.

An unreadable store refuses every merge rather than dropping holds.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Literal

from agent_ops import authority, divisions
from agent_ops.runs import ENV_RUN_ID, SESSION_ENVS, calling_sessions
from agent_ops.sidecars import require_orchestrator

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject

type Authority = Literal["owner", "lead"]
AUTHORITIES: tuple[Authority, ...] = ("owner", "lead")
OWNER_ONLY_ENVS = (
    *SESSION_ENVS,
    ENV_RUN_ID,
    "AGENT_RUNS_UNIT",
    "AGENT_OPS_DISPATCH_ID",
    "AGENT_RUNS_MODE",
    "AGENT_OPS_MODE",
)
_STORE = "merge-holds.json"


class HoldStoreError(RuntimeError):
    """``merge-holds.json`` exists but cannot be read."""


@dataclass(frozen=True)
class Hold:
    """One merge hold and, once released, who released it."""

    id: str
    key: str
    reason: str
    authority: Authority
    created: float
    source: str = "cli"
    detail: str = ""
    released: float | None = None
    released_by: str = ""
    release_note: str = ""

    def describe(self) -> str:
        """Say what holds the merge and how to release it."""
        what = f"{self.reason}: {self.detail}" if self.detail else self.reason
        if self.source == "receipt":
            return what
        if self.source == "store":
            return f"merge holds {what}"
        return (
            f"merge hold {self.id} on {self.key} ({what}); {self.authority} "
            f"releases it with agent-ops hold release {self.id}"
        )


def store_path(state_dir: Path | None = None) -> Path:
    return (divisions.state_path() if state_dir is None else state_dir) / _STORE


def _decode(row: JsonObject) -> Hold | None:
    text = {k: v for k, v in row.items() if isinstance(v, str)}
    created, released = row.get("created"), row.get("released")
    authority = text.get("authority", "")
    if not (text.get("id") and text.get("key") and text.get("reason")):
        return None
    if authority not in AUTHORITIES or not isinstance(created, int | float):
        return None
    return Hold(
        text["id"],
        text["key"],
        text["reason"],
        "owner" if authority == "owner" else "lead",
        float(created),
        text.get("source", "cli"),
        text.get("detail", ""),
        float(released) if isinstance(released, int | float) else None,
        text.get("released_by", ""),
        text.get("release_note", ""),
    )


def _load(path: Path) -> list[Hold]:
    rows = divisions.read_json_list(path)
    holds = [hold for row in rows if (hold := _decode(row)) is not None]
    raw = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    if len(holds) != len(rows) or (not rows and raw not in {"", "[]"}):
        raise HoldStoreError(f"{path} is unreadable; fix or remove it.")
    return holds


def load_holds(state_dir: Path | None = None) -> list[Hold]:
    """Every hold, open and released, oldest first."""
    return _load(store_path(state_dir))


def add_hold(hold: Hold, *, state_dir: Path | None = None) -> Hold:
    """Store ``hold`` unless one with its key, reason and source exists; return the stored one."""
    path = store_path(state_dir)
    with divisions.file_lock(path):
        holds = _load(path)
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
        holds = _load(path)
        found = next((h for h in holds if h.id == ident), None)
        if found is None:
            return f"No merge hold {ident}."
        refused = release_refusal(found, environ)
        if refused is not None:
            return refused
        done = replace(
            found,
            released=time.time(),
            released_by=_releaser(environ),
            release_note=note,
        )
        divisions.write_json_list(
            path, [asdict(done if h.id == ident else h) for h in holds]
        )
    return done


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
