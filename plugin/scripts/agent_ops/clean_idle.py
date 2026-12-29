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

_WORKTREES_DIR, _DISPATCH_PREFIX = ".worktrees", "dispatch-"
_field = clean_idle_store.field


def pane_cwds(pane: JsonObject, agent: JsonObject | None) -> tuple[str, ...]:
    """Return deduplicated non-empty ``cwd`` and ``foreground_cwd`` paths."""
    vals = (
        v
        for row in (pane, agent)
        for key in ("cwd", "foreground_cwd")
        if (v := _field(row, key).strip())
    )
    return tuple(dict.fromkeys(vals))


def _worktree_entry(raw_path: str) -> str:
    parts = Path(raw_path.removesuffix(" (deleted)")).parts
    try:
        return parts[parts.index(_WORKTREES_DIR) + 1]
    except (ValueError, IndexError):
        return ""


def _pane_token(pane: JsonObject, key: str) -> str:
    tokens = pane.get("tokens")
    return _field(tokens, key) if isinstance(tokens, JsonObject) else ""


def _dispatch_ids(pane: JsonObject, cwds: Sequence[str]) -> tuple[str, ...]:
    dids = [
        e.removeprefix(_DISPATCH_PREFIX)
        for c in cwds
        if (e := _worktree_entry(c)).startswith(_DISPATCH_PREFIX)
    ]
    tok = _pane_token(pane, "dispatch")
    return (*dids, tok) if tok else tuple(dids)


def _match_worktree(
    ctx: IdleContext, pane: JsonObject, who: str, cwds: Sequence[str]
) -> dispatch_worktree.DispatchWorktree | None:
    if who in ctx.by_agent:
        return ctx.by_agent[who]
    hit = next((r for c in cwds if (r := ctx.by_worktree.get(c.rstrip("/")))), None)
    return hit or next(
        (r for d in _dispatch_ids(pane, cwds) if (r := ctx.by_dispatch.get(d))), None
    )


def dispatch_record_for_pane(
    ctx: IdleContext, pane: JsonObject, ag: JsonObject | None, *, launch_id: str = ""
) -> dispatch_worktree.DispatchWorktree | None:
    """Return the dispatch worktree record a worker pane belongs to, if any."""
    who = _field(ag, "name") or _field(pane, "name")
    return _match_worktree(ctx, pane, who, pane_cwds(pane, ag)) or ctx.by_dispatch.get(
        launch_id
    )


def dispatch_id_for_pane(
    ctx: IdleContext, pane: JsonObject, ag: JsonObject | None
) -> str:
    """Return the dispatch ID associated with a worker pane, if any."""
    return clean_receipt.dispatch_id_for_pane(
        ctx.dispatch_by_pane, ctx.dispatch_by_agent, pane, ag
    )


def dispatch_for_pane(
    ctx: IdleContext, pane: JsonObject, ag: JsonObject | None
) -> tuple[str, dispatch_worktree.DispatchWorktree | None]:
    """Return a worker pane's dispatch ID and worktree record."""
    did = dispatch_id_for_pane(ctx, pane, ag)
    return did, dispatch_record_for_pane(ctx, pane, ag, launch_id=did)


def _has_deleted_worktree(
    cwds: Sequence[str], rec: dispatch_worktree.DispatchWorktree | None
) -> bool:
    gone_rec = rec is not None and not Path(rec.worktree).is_dir()
    return gone_rec or any(_worktree_entry(c) and not Path(c).is_dir() for c in cwds)


def has_deleted_worktree(
    pane: JsonObject,
    ag: JsonObject | None,
    rec: dispatch_worktree.DispatchWorktree | None,
) -> bool:
    """True when the pane points to a worktree directory that no longer exists."""
    return _has_deleted_worktree(pane_cwds(pane, ag), rec)


def _worktree_matches_run(cwds: Sequence[str], run_ids: frozenset[str]) -> bool:
    ents = [e for c in cwds if (e := _worktree_entry(c)).startswith("run-")]
    return any(
        e == f"run-{r}" or e.startswith(f"run-{r}-") for e in ents for r in run_ids
    )


def _dispatch_ended(
    ctx: IdleContext,
    pane: JsonObject,
    ag: JsonObject | None,
    rec: dispatch_worktree.DispatchWorktree | None,
) -> bool:
    if rec is not None:
        return rec.status != "active"
    did = dispatch_id_for_pane(ctx, pane, ag)
    return bool(did and did in ctx.brief_runs)


def idle_close_reason(
    ctx: IdleContext,
    pane: JsonObject,
    ag: JsonObject | None,
    entry: IdleEntry,
    cutoff: float,
) -> str:
    """Why an unfocused idle pane can close, or empty when it should stay open."""
    if entry.since <= cutoff:
        return "idle grace expired"
    if ctx.remote:
        return "dispatch ended" if _dispatch_ended(ctx, pane, ag, None) else ""
    cwds, rec = pane_cwds(pane, ag), dispatch_record_for_pane(ctx, pane, ag)
    if _has_deleted_worktree(cwds, rec):
        return "worktree removed"
    if _dispatch_ended(ctx, pane, ag, rec):
        return "dispatch ended"
    ended = ctx.ended_runs and (
        _pane_token(pane, "run") in ctx.ended_runs
        or _worktree_matches_run(cwds, ctx.ended_runs)
        or clean_idle_store.session_run_ended(ctx, pane, ag)
    )
    return "run ended" if ended else ""
