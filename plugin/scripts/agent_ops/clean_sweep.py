"""Judge one worker pane per call: close it, hold it, or track it as idle."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import clean_hold, clean_idle, clean_idle_store, clean_wait, divisions

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject

_CLOSEABLE_STATUSES = frozenset({"exited", "stopped"})
DEFAULT_IDLE_GRACE = "10m"
DEFAULT_NUDGE_GRACE = clean_hold.DEFAULT_NUDGE_GRACE
_field = clean_idle_store.field


@dataclass(frozen=True)
class CleanOptions:
    """Options controlling one deterministic ``agent-ops clean`` sweep."""

    session_age: str = "7d"
    include_done: bool = True
    include_idle: bool = False
    idle_grace: str = DEFAULT_IDLE_GRACE
    nudge_grace: str = DEFAULT_NUDGE_GRACE
    dry_run: bool = False
    force: bool = False
    apply: bool = False
    host_sessions: bool = False


@dataclass(frozen=True)
class PaneEnv:
    """Herdr rows, dispatch state and cutoffs shared by every pane in a sweep."""

    worker_ws: Mapping[str, str]
    oversee_ws: Mapping[str, str]
    tab_labels: Mapping[str, str]
    agents_by_pane: Mapping[str, JsonObject]
    interactive_panes: frozenset[str]
    idle_ctx: clean_idle.IdleContext
    tracked_idle: Mapping[str, clean_idle.IdleEntry]
    moment: float
    idle_cutoff: float
    hold: clean_hold.HoldContext
    machine: str = ""
    remote_ssh: tuple[str, str] = ("", "")


type PendingClose = tuple[
    JsonObject, JsonObject | None, str, clean_idle.IdleEntry | None
]


@dataclass
class SweepAcc:
    """Panes closed, errors, idle entries and hold results gathered by a sweep."""

    closed: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    next_tracked: dict[str, clean_idle.IdleEntry] = field(default_factory=dict)
    hold: clean_hold.HoldTally = field(default_factory=clean_hold.HoldTally)
    pending: list[PendingClose] = field(default_factory=list)
    dirty_lines: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Sweep:
    """One sweep's shared state, options, Herdr runner and accumulator."""

    env: PaneEnv
    opts: CleanOptions
    herdr: Runner
    acc: SweepAcc


def _is_protected_pane(row: JsonObject, pane_id: str, env: PaneEnv) -> bool:
    """Whether the pane belongs to an operator or a standing desk."""
    lbls = (
        env.tab_labels.get(_field(row, "tab_id"), ""),
        _field(row, "tab_label"),
        _field(row, "label"),
    )
    who = (
        _field(env.agents_by_pane.get(pane_id), "name"),
        _field(row, "name"),
        _field(row, "agent_name"),
    )
    workspace = env.worker_ws.get(_field(row, "workspace_id"))
    general_lbl = divisions.GENERAL_WORKER_LABEL
    general_prefixes = (divisions.GENERAL_WORKER_TAB_PREFIX, f"{general_lbl}-")
    managed_general = any(
        lbl == general_lbl or lbl.startswith(general_prefixes) for lbl in lbls
    ) or any(n.startswith("ao-") for n in who)
    unmanaged = workspace == general_lbl and not managed_general
    return (
        row.get("focused") is True
        or unmanaged
        or pane_id in env.interactive_panes
        or any(divisions.is_interactive_label(lbl) for lbl in lbls)
        or any(n == "oversee" or n.startswith("ovr-") for n in who)
    )


def _immediate_statuses(opts: CleanOptions) -> frozenset[str]:
    allowed = set(_CLOSEABLE_STATUSES)
    if opts.include_done:
        allowed.add("done")
    if opts.include_idle:
        allowed.add("idle")
    return frozenset(allowed)


def _receipt_held(
    sweep: Sweep,
    row: JsonObject,
    agent: JsonObject | None,
    binding: tuple[DispatchWorktree | None, str],
) -> bool:
    """Apply the live-run and completion-receipt holds."""
    from agent_ops import clean_cli

    pid, env = _field(row, "pane_id"), sweep.env
    key = clean_cli.pane_key(env.machine, pid)
    if clean_idle.in_live_run_worktree(env.idle_ctx, row, agent):
        sweep.acc.hold.hold_pane(key, "live run worktree")
        return True
    record, did = binding
    gone = not (record or env.idle_ctx.remote)
    if gone and clean_idle.has_deleted_worktree(row, agent, None):
        return False
    if agent is None and record is None and not did:
        return False
    cwds = clean_idle.pane_cwds(row, agent)
    if env.machine and clean_cli.remote_dirty(*env.remote_ssh, cwds):
        sweep.acc.hold.hold_pane(key, "uncommitted worktree changes")
        return True
    entry = clean_idle.idle_entry_for_pane(
        key, row, agent, env.tracked_idle, env.moment
    )
    verdict = clean_hold.judge(env.hold, record, pid, entry.since, did)
    if sweep.acc.hold.add(key, verdict):
        sweep.acc.next_tracked[key] = entry
    return verdict.held


def _held(sweep: Sweep, row: JsonObject, agent: JsonObject | None, status: str) -> bool:
    """Whether a candidate worker pane still needs to stay open."""
    from agent_ops import clean_cli

    if sweep.opts.force:
        return False
    pid, ctx = _field(row, "pane_id"), sweep.env.idle_ctx
    key = clean_cli.pane_key(sweep.env.machine, pid)
    if clean_hold.has_live_work(sweep.herdr, pid):
        sweep.acc.hold.hold_pane(key, "live background task or child process")
        return True
    did = clean_idle.dispatch_id_for_pane(ctx, row, agent)
    record = clean_idle.dispatch_record_for_pane(ctx, row, agent, launch_id=did)
    live = status not in _CLOSEABLE_STATUSES
    if live and _receipt_held(sweep, row, agent, (record, did)):
        return True
    if clean_wait.active_dispatch_held(sweep.env.hold, record, remote=ctx.remote):
        sweep.acc.hold.hold_pane(key, "active dispatch")
        return True
    return False


def _evaluate_idle(
    row: JsonObject, agent: JsonObject | None, status: str, pid: str, sweep: Sweep
) -> None:
    from agent_ops import clean_cli

    env = sweep.env
    key = clean_cli.pane_key(env.machine, pid)
    entry = clean_idle.idle_entry_for_pane(
        key, row, agent, env.tracked_idle, env.moment
    )
    reason = clean_cli.idle_reason(env.idle_ctx, row, agent, entry, env.idle_cutoff)
    if reason and _held(sweep, row, agent, status):
        return
    if reason:
        sweep.acc.pending.append((row, agent, reason, entry))
    else:
        sweep.acc.next_tracked[key] = entry


def evaluate_pane(row: JsonObject, sweep: Sweep) -> None:
    """Queue a pane to close, hold it, or keep tracking it as idle."""
    env, opts, acc = sweep.env, sweep.opts, sweep.acc
    pid = _field(row, "pane_id")
    if not pid or _field(row, "workspace_id") not in env.worker_ws:
        return
    if _is_protected_pane(row, pid, env):
        return
    agent = env.agents_by_pane.get(pid)
    raw = _field(row, "agent_status") or _field(agent, "agent_status")
    status = raw.strip().lower()
    if status in _immediate_statuses(opts):
        if not _held(sweep, row, agent, status):
            prefix = "forced: " if opts.force else ""
            acc.pending.append((row, agent, f"{prefix}agent status {status}", None))
        return
    bare = status in ("", "unknown") and agent is None
    if (status == "idle" or bare) and opts.include_done:
        _evaluate_idle(row, agent, status, pid, sweep)
