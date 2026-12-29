"""Close only a waiting finished worker's pane; its worktree, branch and record stay."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Protocol

from agent_ops import (
    clean_idle,
    clean_receipt,
    dispatch_worktree,
    merge_holds,
    runs,
)
from agent_ops import clean_pane_evidence as evidence
from agent_ops import clean_pane_identity as identity
from agent_ops.clean_idle_store import field

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.clean_idle_store import IdleContext
    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

_WAITING = "waiting on lead: open brief "


class _Hold(Protocol):
    git: Final[Runner]


class _Env(Protocol):
    idle_ctx: Final[IdleContext]
    agents_by_pane: Final[Mapping[str, JsonObject]]
    hold: Final[_Hold]
    machine: Final[str]


class _Opts(Protocol):
    dry_run: Final[bool]
    include_done: Final[bool]
    force: Final[bool]
    shutdown_all: Final[bool]


class _Tally(Protocol):
    held: Final[list[str]]
    reasons: Final[dict[str, str]]


class _Acc(Protocol):
    errors: Final[list[str]]
    pane_only: Final[dict[str, str]]
    hold: Final[_Tally]


class _Sweep(Protocol):
    """The parts of a clean sweep this step reads and records into."""

    env: Final[_Env]
    opts: Final[_Opts]
    herdr: Final[Runner]
    acc: Final[_Acc]


def _held_or_fenced(sweep: _Sweep, keys: set[str]) -> bool:
    """An open merge hold or a retirement fence; raises when holds are unreadable."""
    holds = merge_holds.load_holds(sweep.env.idle_ctx.state_dir)
    if any(h.released is None and h.key in keys for h in holds):
        return True
    return any(map(merge_holds.fenced, keys))


def _idle_tip(
    sweep: _Sweep, row: JsonObject, agent: JsonObject, did: str
) -> str | None:
    """The branch tip when this exact worker is safe to close, else None."""
    ctx, git = sweep.env.idle_ctx, sweep.env.hold.git
    found = identity.launch(ctx, did)
    if found is None or not identity.exact_launch(row, agent, found, did):
        return None
    rows = dispatch_worktree.load_worktrees(ctx.state_dir)
    rec = next((r for r in rows if r.dispatch_id == did), None)
    if rec is not None and (
        rec.status not in ("active", "conflict")
        or (rec.repo, rec.agent) != (found.get("repo"), agent.get("name"))
    ):
        return None
    if _held_or_fenced(sweep, {did, rec.branch if rec else f"dispatch/{did}"}):
        return None
    repo = identity.read_only_repo(ctx, row, agent) if rec is None else ""
    tip = evidence.checkout_tip(git, rec, clean_idle.pane_cwds(row, agent), repo)
    pid = field(row, "pane_id")
    busy = clean_receipt.pane_has_live_children(sweep.herdr, pid, require_evidence=True)
    if busy or not evidence.idle_screen(sweep.herdr, pid, field(agent, "agent")):
        return None
    return tip


def _close(sweep: _Sweep, row: JsonObject, brief: str) -> bool:
    """Close the pane when every check passes; False keeps the original hold."""
    ctx, pid = sweep.env.idle_ctx, field(row, "pane_id")
    agent = sweep.env.agents_by_pane.get(pid)
    did = clean_idle.dispatch_id_for_pane(ctx, row, agent)
    record = clean_idle.dispatch_record_for_pane(ctx, row, agent, launch_id=did)
    did = record.dispatch_id if record else did
    if agent is None or clean_receipt.waiting_briefs(ctx.state_dir).get(did) != brief:
        return False
    tip = _idle_tip(sweep, row, agent, did)
    if tip is None or not identity.same_done_worker(sweep.herdr, row, agent):
        return False
    if sweep.opts.dry_run:
        return True
    runs.log_event("pane-only-close", dispatch=did, pane=pid, brief=brief, tip=tip)
    if not identity.same_done_worker(sweep.herdr, row, agent):
        return False
    result = sweep.herdr(["pane", "close", pid])
    if result.returncode:
        sweep.acc.errors.append(f"{pid}: {result.stderr.strip() or result.returncode}")
    return not result.returncode


def retire(sweep: _Sweep, pane_rows: list[JsonObject]) -> None:
    """Close local finished panes held only because their own brief is open."""
    opts = sweep.opts
    if sweep.env.machine or opts.force or opts.shutdown_all or not opts.include_done:
        return
    rows = {field(r, "pane_id"): r for r in pane_rows}
    hold = sweep.acc.hold
    for pid, reason in list(hold.reasons.items()):
        row = rows.get(pid)
        if row is None or not reason.startswith(_WAITING):
            continue
        try:
            closed = _close(sweep, row, reason.removeprefix(_WAITING))
        except (OSError, RuntimeError, ValueError, merge_holds.HoldStoreError) as exc:
            sweep.acc.errors.append(f"{pid}: pane-only closure: {exc}")
            continue
        if closed:
            sweep.acc.pane_only[pid] = reason
            hold.held[:] = [p for p in hold.held if p != pid]
            del hold.reasons[pid]
