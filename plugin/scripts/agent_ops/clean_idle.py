"""Idle ephemeral worker pane classification for ``agent-ops clean``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_idle_store, clean_receipt
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops import dispatch_worktree

IdleContext = clean_idle_store.IdleContext
IdleEntry = clean_idle_store.IdleEntry
idle_entry_for_pane = clean_idle_store.idle_entry_for_pane
load_idle_context = clean_idle_store.load_idle_context
load_idle_tracker = clean_idle_store.load_idle_tracker
save_idle_tracker = clean_idle_store.save_idle_tracker

_WORKTREES_DIR = ".worktrees"
_DISPATCH_PREFIX = "dispatch-"
_field = clean_idle_store.field


def _pane_cwds(pane: JsonObject, agent: JsonObject | None) -> tuple[str, ...]:
    vals = [
        val
        for row in (pane, agent)
        for key in ("cwd", "foreground_cwd")
        if (val := _field(row, key).strip())
    ]
    return tuple(dict.fromkeys(vals))


def _worktree_entry(raw_path: str) -> str:
    parts = Path(raw_path).parts
    if _WORKTREES_DIR not in parts:
        return ""
    idx = parts.index(_WORKTREES_DIR) + 1
    return parts[idx] if idx < len(parts) else ""


def _pane_token(pane: JsonObject, key: str) -> str:
    tokens = pane.get("tokens")
    return _field(tokens, key) if isinstance(tokens, JsonObject) else ""


def _dispatch_ids(pane: JsonObject, cwds: Sequence[str]) -> tuple[str, ...]:
    from_cwds = [
        entry.removeprefix(_DISPATCH_PREFIX)
        for cwd in cwds
        if (entry := _worktree_entry(cwd)).startswith(_DISPATCH_PREFIX)
    ]
    token_did = _pane_token(pane, "dispatch")
    if token_did:
        from_cwds.append(token_did)
    return tuple(from_cwds)


def _match_worktree(
    ctx: IdleContext,
    pane: JsonObject,
    agent_name: str,
    cwds: Sequence[str],
) -> dispatch_worktree.DispatchWorktree | None:
    if agent_name in ctx.by_agent:
        return ctx.by_agent[agent_name]
    by_path = next(
        (rec for cwd in cwds if (rec := ctx.by_worktree.get(cwd.rstrip("/")))),
        None,
    )
    if by_path is not None:
        return by_path
    return next(
        (rec for did in _dispatch_ids(pane, cwds) if (rec := ctx.by_dispatch.get(did))),
        None,
    )


def dispatch_record_for_pane(
    ctx: IdleContext, pane: JsonObject, agent: JsonObject | None
) -> dispatch_worktree.DispatchWorktree | None:
    """Return the dispatch worktree record a worker pane belongs to, if any."""
    who = _field(agent, "name") or _field(pane, "name")
    return _match_worktree(ctx, pane, who, _pane_cwds(pane, agent))


def dispatch_id_for_pane(
    ctx: IdleContext, pane: JsonObject, agent: JsonObject | None
) -> str:
    """Return the dispatch ID associated with a worker pane, if any."""
    return clean_receipt.dispatch_id_for_pane(
        ctx.dispatch_by_pane, ctx.dispatch_by_agent, pane, agent
    )


def _has_deleted_worktree(
    cwds: Sequence[str], record: dispatch_worktree.DispatchWorktree | None
) -> bool:
    if record is not None and not Path(record.worktree).is_dir():
        return True
    return any(_worktree_entry(cwd) and not Path(cwd).is_dir() for cwd in cwds)


def has_deleted_worktree(
    pane: JsonObject,
    agent: JsonObject | None,
    record: dispatch_worktree.DispatchWorktree | None,
) -> bool:
    """True when the pane points to a worktree directory that no longer exists."""
    return _has_deleted_worktree(_pane_cwds(pane, agent), record)


def _worktree_matches_run(cwds: Sequence[str], run_ids: frozenset[str]) -> bool:
    entries = [e for cwd in cwds if (e := _worktree_entry(cwd)).startswith("run-")]
    return any(
        entry == f"run-{rid}" or entry.startswith(f"run-{rid}-")
        for entry in entries
        for rid in run_ids
    )


def _dispatch_ended(
    ctx: IdleContext,
    pane: JsonObject,
    agent: JsonObject | None,
    record: dispatch_worktree.DispatchWorktree | None,
) -> bool:
    if record is not None:
        return record.status != "active"
    did = dispatch_id_for_pane(ctx, pane, agent)
    return bool(did and did in ctx.brief_runs)


def in_live_run_worktree(
    ctx: IdleContext, pane: JsonObject, agent: JsonObject | None
) -> bool:
    """Whether the pane is in an existing worktree owned by a live run."""
    cwds = tuple(cwd for cwd in _pane_cwds(pane, agent) if Path(cwd).is_dir())
    return _worktree_matches_run(cwds, ctx.live_runs)


def idle_close_reason(
    ctx: IdleContext,
    pane: JsonObject,
    agent: JsonObject | None,
    entry: IdleEntry,
    cutoff: float,
) -> str:
    """Why an unfocused idle pane can close, or empty when it should stay open."""
    if entry.since <= cutoff:
        return "idle grace expired"
    cwds = _pane_cwds(pane, agent)
    record = dispatch_record_for_pane(ctx, pane, agent)
    if _has_deleted_worktree(cwds, record):
        return "worktree removed"
    if _dispatch_ended(ctx, pane, agent, record):
        return "dispatch ended"
    ended = ctx.ended_runs and (
        _pane_token(pane, "run") in ctx.ended_runs
        or _worktree_matches_run(cwds, ctx.ended_runs)
        or clean_idle_store.session_run_ended(ctx, pane, agent)
    )
    return "run ended" if ended else ""
