"""Guard 2: acknowledging a ready-work check needs dispatch or exact-file hold evidence."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import desk_ready, dispatch_worktree_store, guards_base, merge_holds
from agent_ops import guards_evidence as ev
from agent_ops.commands import make_runner
from agent_ops.merge_hold_gate import ready_work_keys

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree
    from agent_ops.handoff_records import Handoff

    type AckIdFn = Callable[[str], Handoff | None]

GUARD = "ready_ack"
_KEY_RE = re.compile(r"`(ready-work:[^`\s]+)`")


@dataclass(frozen=True)
class _Ctx:
    division: str
    state: Path
    records: tuple[DispatchWorktree, ...]
    holds: tuple[merge_holds.Hold, ...]
    git: Runner

    def active(self, ident: str) -> DispatchWorktree | None:
        """The cited dispatch, when it is active and belongs to this division."""
        want = (ident, "active", self.division)
        return next(
            (r for r in self.records if (r.dispatch_id, r.status, r.division) == want),
            None,
        )


def _hold_refusal(ctx: _Ctx, ident: str, item: str) -> str:
    """Empty when an open hold proves ``item`` waits on files an active dispatch edits."""
    hold = next((h for h in ctx.holds if h.id == ident and h.released is None), None)
    if hold is None:
        return f"hold {ident} is not open"
    files = ev.detail_list(hold.detail, "files")
    listed = {ev.token(i) for i in ev.detail_list(hold.detail, "items")}
    if not files or ev.token(item) not in listed:
        return f"hold {ident} detail needs `files:` and an `items:` line naming {item}"
    owner = ctx.active(hold.key)
    if owner is None:
        return f"hold {ident} key {hold.key} is not an active {ctx.division} dispatch"
    changed = ev.changed_files(Path(owner.worktree), owner.base_commit, ctx.git)
    extra = ", ".join(sorted(set(files) - changed))
    return (
        f"hold {ident} lists files {owner.dispatch_id} does not change: {extra}"
        if extra
        else ""
    )


def _item_refusal(ctx: _Ctx, item: str, cited: ev.AckEvidence) -> str:
    for ident in cited.dispatched:
        if ctx.active(ident) and ev.names(ev.task_text(ctx.state, ident), item):
            return ""
    why = [_hold_refusal(ctx, ident, item) for ident in cited.holds]
    if "" in why:
        return ""
    head = f"{item}: no cited active {ctx.division} dispatch names it"
    return "; ".join([head, *why])


def _load(division: str, git: Runner | None) -> _Ctx:
    state = dispatch_worktree_store.state_root()
    try:
        records = tuple(dispatch_worktree_store.load_worktrees(state))
        holds = tuple(merge_holds.load_holds(state))
    except (merge_holds.HoldStoreError, OSError, UnicodeError) as exc:
        raise ev.EvidenceError(str(exc)) from exc
    return _Ctx(division, state, records, holds, git or make_runner("git"))


def _uncovered(
    item: Handoff, cited: ev.AckEvidence, git: Runner | None
) -> tuple[str, str]:
    found = _KEY_RE.search(item.message)
    key = found[1] if found else "ready-work:<division>:<fingerprint>"
    if key in ready_work_keys(item.division, dispatch_worktree_store.state_root()):
        return "", ""
    try:
        ctx = _load(item.division, git)
        snapshot = sorted(desk_ready.snapshot_items(item.message))
        why = [r for i in snapshot if (r := _item_refusal(ctx, i, cited))]
    except ev.EvidenceError as exc:
        return "error", f"ready-work evidence could not be read: {exc}"
    hint = (
        "Cite `--dispatched ID` for each dispatch you launched, `--hold ID` for an "
        f"exact-file hold, or cover the whole check with `{key}`."
    )
    text = f"Ready-work check {item.id} not acknowledged: {'; '.join(why)}. {hint}"
    return ("uncovered", text) if why else ("", "")


def ready_ack_refusal(
    item: Handoff, cited: ev.AckEvidence, *, git: Runner | None = None
) -> str:
    """Why acknowledging ``item`` must be refused, or empty when allowed."""
    ready = item.message.startswith(desk_ready.READY_WORK_MARK)
    if not ready or guards_base.mode(GUARD) == "off":
        return ""
    code, reason = _uncovered(item, cited, git)
    fields = {
        "division": item.division,
        "role": "leader",
        "host": "",
        "session": item.id,
    }
    return guards_base.decide(GUARD, code, reason, fields)


def split_ready(
    items: Sequence[Handoff], cited: ev.AckEvidence
) -> tuple[list[Handoff], bool]:
    """Batch ack: keep covered items; report each skipped ready-work check on stderr."""
    kept: list[Handoff] = []
    for item in items:
        why = ready_ack_refusal(item, cited)
        _ = why and sys.stderr.write(f"agent-ops: skipped {item.id}: {why}\n")
        kept.extend([] if why else [item])
    return kept, len(kept) != len(items)


def guard_ack_id(
    ack: AckIdFn, args: argparse.Namespace, find: Callable[[str], Handoff | None]
) -> AckIdFn:
    """Wrap a single-ID ack so an uncovered ready-work check is refused first."""
    cited = ev.evidence_from(args)

    def run(hid: str) -> Handoff | None:
        item = find(hid)
        why = ready_ack_refusal(item, cited) if item is not None else ""
        _ = why and sys.stderr.write(f"agent-ops: {why}\n")
        return None if why else ack(hid)

    return run
