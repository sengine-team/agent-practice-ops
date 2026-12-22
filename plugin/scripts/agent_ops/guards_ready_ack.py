"""Guard 2: acknowledging a ready-work check needs dispatch or exact-file hold evidence."""

from __future__ import annotations

import re
import sys
from typing import TYPE_CHECKING

from agent_ops import guards_base
from agent_ops import guards_evidence as ev

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence

    from agent_ops.commands import Runner
    from agent_ops.handoff_records import Handoff

    type AckIdFn = Callable[[str], Handoff | None]

from agent_ops.guard_item_checks import Ctx as _Ctx
from agent_ops.guard_item_checks import is_closed as _is_closed
from agent_ops.guard_item_checks import item_refusal as _item_refusal

GUARD = "ready_ack"
_KEY_RE = re.compile(r"`(ready-work:[^`\s]+)`")


def _load(division: str, git: Runner | None) -> _Ctx:
    from agent_ops import dispatch_worktree_store, merge_holds
    from agent_ops.commands import make_runner

    state = dispatch_worktree_store.state_root()
    try:
        records = tuple(dispatch_worktree_store.load_worktrees(state))
        holds = tuple(merge_holds.load_holds(state))
        done_handoffs = ev.done_handoffs(division, state)
        resolved_briefs = ev.resolved_briefs(division, state)
    except (merge_holds.HoldStoreError, OSError, UnicodeError) as exc:
        raise ev.EvidenceError(str(exc)) from exc
    return _Ctx(
        division,
        state,
        records,
        holds,
        git or make_runner("git"),
        done_handoffs,
        resolved_briefs,
    )


type Batch = dict[str, tuple[_Ctx, frozenset[str]]]


def _uncovered(
    item: Handoff, cited: ev.AckEvidence, git: Runner | None, batch: Batch
) -> tuple[str, str]:
    from agent_ops.ready_work_evidence import deferrals

    found = _KEY_RE.search(item.message)
    key = found[1] if found else "ready-work:<division>:<fingerprint>"
    from agent_ops import desk_ready

    members = desk_ready.checked_items(item.message, item.division)
    if not members:
        return "uncovered", "Incomplete or malformed ready-work snapshot"
    try:
        if item.division not in batch:
            ctx = _load(item.division, git)
            batch[item.division] = ctx, deferrals(item.division, ctx.state).waiting
        ctx, waiting = batch[item.division]
        if any(h.key == key and h.released is None for h in ctx.holds):
            return "", ""
        snapshot = sorted(members - waiting)
        why = [r for i in snapshot if (r := _item_refusal(ctx, i, cited))]
    except ev.EvidenceError as exc:
        return "error", f"ready-work evidence could not be read: {exc}"
    hint = (
        "Cite `--dispatched ID` for each dispatch you launched, `--hold ID` for an "
        f"exact-file hold, or record each dependency for `{key}` in a decision brief."
    )
    text = f"Ready-work check {item.id} not acknowledged: {'; '.join(why)}. {hint}"
    return ("uncovered", text) if why else ("", "")


def ready_ack_refusal(
    item: Handoff,
    cited: ev.AckEvidence,
    *,
    git: Runner | None = None,
    batch: Batch | None = None,
) -> str:
    """Why acknowledging ``item`` must be refused, or empty when allowed."""
    from agent_ops import desk_ready

    ready = item.message.startswith(desk_ready.READY_WORK_MARK)
    if not ready or guards_base.mode(GUARD) == "off":
        return ""
    code, reason = _uncovered(item, cited, git, {} if batch is None else batch)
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
    batch: Batch = {}
    for item in items:
        why = ready_ack_refusal(item, cited, batch=batch)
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


def _snapshot_reason(
    ctx: _Ctx, held: set[str], ident: str, key: str, members: frozenset[str]
) -> str:
    if held.intersection({key, ident}) or any(
        member.partition(" ")[2] in held for member in members
    ):
        return "held"
    remaining = sorted(member for member in members if not _is_closed(ctx, member))
    return f"{len(remaining)} unverified, including {remaining[0]}" if remaining else ""


def reconcile(items: Sequence[Handoff], division: str) -> dict[str, str]:
    """An empty reason authorizes only an inbox receipt for this complete snapshot."""
    from agent_ops import desk_ready

    ctx = _load(division, None)
    held = {h.key for h in ctx.holds if h.released is None}
    results: dict[str, str] = {}
    for item in items:
        if item.division != division or not item.message.startswith(
            desk_ready.READY_WORK_MARK
        ):
            continue
        snapshot = desk_ready.exact_snapshot(item.message, division)
        if item.id in results or not snapshot or item.merged_into or item.entries:
            results[item.id] = "ambiguous or incomplete snapshot"
            continue
        results[item.id] = _snapshot_reason(ctx, held, item.id, *snapshot)
    return results
