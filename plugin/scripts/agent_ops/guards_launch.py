"""Ready-work evidence from a dispatch's launch record, for workers with no worktree."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import dispatch_launch, dispatch_stale
from agent_ops.commands import make_runner
from agent_ops.dispatch_worktree_store import worker_reports
from agent_ops.guards_evidence import EvidenceError
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from pathlib import Path

    type Cache = dict[str, set[str] | None]

_READ_ERRORS = (OSError, UnicodeError, ValueError, TypeError)


def _row(state: Path, ident: str) -> JsonObject | None:
    if not ident or "/" in ident or "\\" in ident or ident.startswith("."):
        return None
    path = state / "dispatches" / f"{ident}.json"
    try:
        row = loads_object(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except _READ_ERRORS as exc:
        raise EvidenceError(f"launch record {ident}: {exc}") from exc
    return row if row is not None and row.get("dispatch_id") == ident else None


def _reported(state: Path, ident: str) -> bool:
    try:
        found = worker_reports(state, None)
    except _READ_ERRORS as exc:
        raise EvidenceError(f"worker reports for {ident}: {exc}") from exc
    return any(b.run_id == ident and b.severity in {"info", "blocker"} for b in found)


def _text(row: JsonObject, key: str) -> str:
    value = row.get(key)
    return value.strip() if isinstance(value, str) else ""


def launch_running(
    state: Path, ident: str, division: str, cache: Cache | None = None
) -> bool:
    """Whether a launch record shows ``ident`` still running for ``division``.

    It must name the division, have a launched agent and machine, have filed no
    info or blocker report, not be finished, and its agent must be live on its
    machine. Raises ``EvidenceError`` when that cannot be checked.
    """
    row = _row(state, ident)
    if row is None or row.get("division") != division:
        return False
    agent, machine = _text(row, "agent"), _text(row, "machine")
    if not (agent and machine and _text(row, "agent_kind")):
        return False
    if dispatch_stale.finished(row, None, False) or _reported(state, ident):
        return False
    try:
        live = dispatch_launch.live_agents(
            machine, make_runner("herdr"), {} if cache is None else cache
        )
    except _READ_ERRORS as exc:
        raise EvidenceError(f"hosts for {machine}: {exc}") from exc
    if live is None:
        raise EvidenceError(f"herdr could not list agents on {machine} for {ident}")
    return agent in live
