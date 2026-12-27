"""Guard item checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import guard_dispatch_evidence as gde
from agent_ops import guards_evidence as ev

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops import merge_holds
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree
    from agent_ops.handoff_records import Handoff

    type AckIdFn = Callable[[str], Handoff | None]


@dataclass(frozen=True)
class Ctx:
    division: str
    state: Path
    records: tuple[DispatchWorktree, ...]
    holds: tuple[merge_holds.Hold, ...]
    git: Runner
    done_handoffs: frozenset[str] = frozenset()
    resolved_briefs: frozenset[str] = frozenset()
    live_cache: dict[str, set[str] | None] = field(default_factory=dict)

    tasks: dict[str, str] = field(default_factory=dict)
    running: dict[str, bool] = field(default_factory=dict)
    edits: dict[str, set[str]] = field(default_factory=dict)

    def covers(self, ident: str, item: str) -> bool:
        if ident not in self.tasks:
            self.tasks[ident] = ev.task_text(self.state, ident)
        if not gde.names_for_dispatch(self.tasks[ident], item, self.records, ident):
            return False
        if ident not in self.running:
            self.running[ident] = self.in_flight(ident) or self.completed(ident)
        return self.running[ident]

    def completed(self, ident: str) -> bool:
        """Whether the cited dispatch completed cleanly for this division."""
        if any(r.dispatch_id == ident for r in self.records):
            return any(
                r.dispatch_id == ident
                and r.division == self.division
                and r.status in {"done", "merged", "reaped"}
                for r in self.records
            )
        from agent_ops import guards_launch

        return guards_launch.launch_completed(self.state, ident, self.division)

    def in_flight(self, ident: str) -> bool:
        """Whether the cited dispatch is active, or launched here and still running.

        A dispatch with a worktree record counts only while that record is active.
        One without a record, such as a docs-only or garden worker launched moments
        ago, counts when its launch record names this division, it is not finished,
        and its agent is live on its machine.
        """
        if any(r.dispatch_id == ident for r in self.records):
            return self.active(ident) is not None
        from agent_ops import guards_launch

        return guards_launch.launch_running(
            self.state, ident, self.division, self.live_cache
        )

    def active(self, ident: str) -> DispatchWorktree | None:
        """The cited dispatch, when it is active and belongs to this division."""
        want = (ident, "active", self.division)
        return next(
            (r for r in self.records if (r.dispatch_id, r.status, r.division) == want),
            None,
        )

    def hold_owner(self, key: str) -> DispatchWorktree | None:
        """The cited dispatch when active, or finished and held by an open hold."""
        if (owner := self.active(key)) is not None:
            return owner
        owner = next(
            (
                r
                for r in self.records
                if r.division == self.division and key in {r.dispatch_id, r.branch}
            ),
            None,
        )
        if owner is None or owner.status in {"merged", "reaped", "reverted"}:
            return None
        held_keys = {owner.dispatch_id, owner.branch}
        return (
            owner
            if any(h.released is None and h.key in held_keys for h in self.holds)
            else None
        )


def _hold_refusal(ctx: Ctx, ident: str, item: str) -> str:
    """Empty when an open hold proves ``item`` waits on files a dispatch edits."""
    hold = next((h for h in ctx.holds if h.id == ident and h.released is None), None)
    if hold is None:
        return f"hold {ident} is not open"
    files = ev.detail_list(hold.detail, "files")
    listed = {ev.token(i) for i in ev.detail_list(hold.detail, "items")}
    if not files or ev.token(item) not in listed:
        return f"hold {ident} detail needs `files:` and an `items:` line naming {item}"
    owner = ctx.hold_owner(hold.key)
    if owner is None:
        return (
            f"hold {ident} key {hold.key} is not an active or held"
            f" {ctx.division} dispatch"
        )
    if owner.dispatch_id not in ctx.edits:
        ctx.edits[owner.dispatch_id] = ev.changed_files(
            Path(owner.worktree), owner.base_commit, ctx.git
        )
    changed = ctx.edits[owner.dispatch_id]
    extra = ", ".join(sorted(set(files) - changed))
    return (
        f"hold {ident} lists files {owner.dispatch_id} does not change: {extra}"
        if extra
        else ""
    )


def is_closed(ctx: Ctx, item: str) -> bool:
    kind, sep, ident = item.partition(" ")
    if not sep or not ident:
        return False
    if kind == "handoff":
        return ident in ctx.done_handoffs
    if kind in ("blocker", "brief"):
        return ident in ctx.resolved_briefs
    return False


def item_refusal(ctx: Ctx, item: str, cited: ev.AckEvidence) -> str:
    if is_closed(ctx, item):
        return ""
    for ident in cited.dispatched:
        if ctx.covers(ident, item):
            return ""
    why = [_hold_refusal(ctx, ident, item) for ident in cited.holds]
    if "" in why:
        return ""
    head = f"{item}: no cited active or completed {ctx.division} dispatch names it"
    return "; ".join([head, *why])
