"""Idle ephemeral worker pane classification for ``agent-ops clean``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_idle_store
from agent_ops.jsontypes import JsonObject, loads_object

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


def _has_deleted_worktree(
    cwds: Sequence[str], record: dispatch_worktree.DispatchWorktree | None
) -> bool:
    if record is not None and not Path(record.worktree).is_dir():
        return True
    return any(_worktree_entry(cwd) and not Path(cwd).is_dir() for cwd in cwds)


def _session_run_ended(
    ctx: IdleContext, pane: JsonObject, agent: JsonObject | None
) -> bool:
    for row in (pane, agent):
        sess = row.get("agent_session") if row is not None else None
        sid = _field(sess, "value") if isinstance(sess, JsonObject) else ""
        if sid and Path(sid).name == sid:
            path = ctx.state_dir / "sessions" / f"{sid}.json"
            if path.is_file():
                raw = loads_object(path.read_text("utf-8"))
                return _field(raw, "run_id") in ctx.ended_runs
    return False


def _worktree_run_ended(cwds: Sequence[str], ended_runs: frozenset[str]) -> bool:
    entries = [e for cwd in cwds if (e := _worktree_entry(cwd)).startswith("run-")]
    return any(
        entry == f"run-{rid}" or entry.startswith(f"run-{rid}-")
        for entry in entries
        for rid in ended_runs
    )


def _dispatch_ended(
    ctx: IdleContext,
    pane: JsonObject,
    cwds: Sequence[str],
    record: dispatch_worktree.DispatchWorktree | None,
) -> bool:
    if record is not None:
        return record.status != "active"
    return any(did in ctx.brief_runs for did in _dispatch_ids(pane, cwds))


def should_close_idle_pane(
    ctx: IdleContext,
    pane: JsonObject,
    agent: JsonObject | None,
    entry: IdleEntry,
    cutoff: float,
) -> bool:
    """True when an unfocused idle worker pane should be closed automatically."""
    if entry.since <= cutoff:
        return True
    cwds = _pane_cwds(pane, agent)
    record = dispatch_record_for_pane(ctx, pane, agent)
    if _has_deleted_worktree(cwds, record) or _dispatch_ended(ctx, pane, cwds, record):
        return True
    if not ctx.ended_runs:
        return False
    return (
        _pane_token(pane, "run") in ctx.ended_runs
        or _worktree_run_ended(cwds, ctx.ended_runs)
        or _session_run_ended(ctx, pane, agent)
    )
