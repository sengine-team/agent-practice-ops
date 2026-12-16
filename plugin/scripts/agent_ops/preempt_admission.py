"""Priority holds used by dispatch admission and queue draining."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import division_pause, preempt, preempt_format, preempt_store, priority

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass(frozen=True)
class DispatchHolds:
    """One snapshot of the priority cutoff and manually paused divisions."""

    cutoff: int
    owner_paused: frozenset[str]

    def permits(self, division: str, rank: int) -> bool:
        """Whether this dispatch may start under the current holds."""
        return rank <= self.cutoff and division not in self.owner_paused


def dispatch_holds() -> DispatchHolds:
    """Read the holds once for a pass over the queue."""
    records = preempt_store.load_records()
    cutoff = min(
        (record.cutoff_rank for record in records), default=max(priority.NAMES)
    )
    return DispatchHolds(cutoff, division_pause.paused(owner_only=True))


def hold_note(
    base_note: str,
    target: tuple[str, str, str, int, float],
    *,
    local_ok: bool,
    still_queued: Callable[[], bool],
) -> str:
    """Preempt lower-priority work on RAM-short high-priority holds and annotate."""
    trigger_id, repo_name, division, rank, now = target
    if local_ok or rank != priority.LEVELS["high"]:
        return base_note
    opts = preempt.PreemptOptions(
        below="high",
        reason=f"high-priority dispatch {trigger_id} for {repo_name}",
        trigger_id=trigger_id,
        exclude_division=division,
        now=now,
    )
    with preempt_store.lifecycle_lock():
        if not still_queued():
            return base_note
        result = preempt.apply_below(opts)
    if result.record is None:
        return base_note
    line = preempt_format.summary_line(result.record, prefix="preempted")
    return f"{base_note}\n{line}"
