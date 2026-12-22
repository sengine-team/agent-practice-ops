"""Name the caller that releases a merge hold."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import authority, divisions
from agent_ops.runs import calling_sessions

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


def releaser(environ: Mapping[str, str], owner_only_envs: Sequence[str]) -> str:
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
