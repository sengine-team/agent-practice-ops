"""Hand the panes this sweep holds for work or leftover processes to the stale sweep."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import clean_dirty, clean_hold
from agent_ops.clean_idle_store import field
from agent_ops.clean_stale_reap import ReapHooks, StalePane, StaleSweep, reap_stale

if TYPE_CHECKING:
    from agent_ops.clean_sweep import Sweep
    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

_STALE_REASONS = (
    clean_hold.LIVE_CHILD,
    "uncommitted worktree changes",
    "cannot verify merge ancestry",
    "unmerged commits",
)


def reap(
    sweep: Sweep, pane_rows: list[JsonObject], hooks: ReapHooks | None = None
) -> None:
    """Close this machine's stale panes, and drop the hold of each one closed."""
    env, acc, held = sweep.env, sweep.acc, sweep.acc.hold
    if any((env.machine, sweep.opts.shutdown_all, sweep.opts.force)):
        return

    def close(herdr: Runner, pid: str, why: str) -> bool:
        closed = clean_dirty.attempt_close(replace(sweep, herdr=herdr), pid, why)
        if closed:
            held.held[:] = [p for p in held.held if p != pid]
            _ = held.reasons.pop(pid, None)
        return closed

    rows, agents = {field(r, "pane_id"): r for r in pane_rows}, env.agents_by_pane
    panes = [
        StalePane(pid, rows[pid], agents.get(pid), why, why == clean_hold.LIVE_CHILD)
        for pid, why in held.reasons.items()
        if pid in rows and pid not in acc.closed
        if any(map(why.__contains__, _STALE_REASONS))
    ]
    stale = StaleSweep(
        sweep.herdr,
        env.hold.git,
        env.hold.state_dir,
        env.moment,
        sweep.opts.dry_run,
        env.idle_ctx,
        env.hold.auto_reap,
        close,
        acc.errors.append,
        acc.dirty_lines.append,
    )
    reap_stale(stale, panes, hooks or ReapHooks())
