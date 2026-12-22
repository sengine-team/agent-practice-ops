"""Safe-checkpoint PreToolUse and Stop hook checks for preempted dispatches."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.preempt_store import PreemptionRecord

_UNSAFE_SHELL = re.compile(r"[;&|<>`#\n\r]|\$\(")
_ALLOWED_SUBCOMMANDS = frozenset({"status", "list", "events", "release"})


def checkpoint_agent_ops(command: str) -> bool:
    """Whether ``command`` is a read-only or release ``agent-ops`` checkpoint command."""
    if not command or _UNSAFE_SHELL.search(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if len(words) < 2 or Path(words[0]).name != "agent-ops":
        return False
    sub = words[1]
    if sub in _ALLOWED_SUBCOMMANDS:
        return True
    return sub == "pause" and "--status" in words[2:] and "--below" not in words[2:]


def find_active_dispatch(dispatch_id: str) -> PreemptionRecord | None:
    """Return the active preemption holding ``dispatch_id``, or None."""
    from agent_ops import preempt_store

    if not dispatch_id or not preempt_store.store_path().is_file():
        return None
    for rec in preempt_store.load_records():
        if any(item.dispatch_id == dispatch_id for item in rec.dispatches):
            return rec
    return None


def is_dispatch_preempted(environ: Mapping[str, str]) -> bool:
    """Whether the calling dispatched worker is held by an active preemption."""
    did = environ.get("AGENT_OPS_DISPATCH_ID", "").strip()
    return find_active_dispatch(did) is not None


def dispatch_checkpoint_reason(
    environ: Mapping[str, str], *, may_checkpoint: bool
) -> str:
    """Deny reason for non-checkpoint tool calls of a preempted worker, or empty."""
    if may_checkpoint:
        return ""
    did = environ.get("AGENT_OPS_DISPATCH_ID", "").strip()
    rec = find_active_dispatch(did)
    if rec is None:
        return ""
    return (
        f"Dispatch {did} is paused for higher-priority work ({rec.reason}). "
        "Commit your WIP on your branch and stop cleanly (do not file a gate: pass brief); "
        "you will be resumed afterward."
    )
