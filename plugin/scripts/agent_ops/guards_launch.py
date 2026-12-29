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

    from agent_ops.brief_records import Brief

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


def _reports(state: Path, ident: str) -> list[Brief]:
    try:
        found = worker_reports(state, None)
    except _READ_ERRORS as exc:
        raise EvidenceError(f"worker reports for {ident}: {exc}") from exc
    return [b for b in found if b.run_id == ident]


def _reported(state: Path, ident: str) -> bool:
    return any(b.severity in {"info", "blocker"} for b in _reports(state, ident))


def launch_completed(state: Path, ident: str, division: str) -> bool:
    """Whether a division launch record filed an info report or finished cleanly."""
    row = _row(state, ident)
    if row is None or row.get("division") != division:
        return False
    if row.get("agent_kind") == "failed":
        return False
    reports = _reports(state, ident)
    if any(b.severity == "blocker" and b.resolved is None for b in reports):
        return False
    has_info = any(b.severity == "info" for b in reports)
    return has_info or dispatch_stale.finished(row, None, has_info)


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
    if not (agent and machine) or _text(row, "agent_kind") in ("", "failed"):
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
