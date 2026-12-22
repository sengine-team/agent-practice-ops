"""Handoff archiving helpers for deterministic garden upkeep."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import divisions, garden_prune_decisions, wake
from agent_ops.handoff_journal import journal_ids
from agent_ops.handoff_migration import Migration
from agent_ops.handoff_records import Handoff, decode_handoff

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.garden_prune import PrunePolicy
    from agent_ops.jsontypes import JsonObject


@dataclass(frozen=True)
class _HandoffPruneContext:
    archive_root: Path
    now: float
    policy: PrunePolicy
    allowed: frozenset[str] | None
    obsolete: set[str]
    linked: frozenset[tuple[str, str]]
    deps: set[str]
    awaited: set[str]
    moving_ids: set[str]


def handoff_queue_files(root: Path) -> list[Path]:
    files = list(root.glob("*.json"))
    inbox_dir = root / "inbox"
    if inbox_dir.is_dir():
        files.extend(
            p for p in inbox_dir.glob("*.json") if not p.name.endswith(".delivery.json")
        )
    return sorted(files)


def _open_handoff_dependencies(files: Sequence[Path]) -> set[str]:
    deps: set[str] = set()
    for path in files:
        for raw in divisions.read_json_list(path):
            item = decode_handoff(raw)
            if item is not None and item.done is None and item.after_handoff:
                deps.add(item.after_handoff)
    return deps


def _awaited_receipts(state_dir: Path) -> set[str]:
    """Route and review receipts whose decision row has yet to record them as done."""
    return {
        value
        for row in divisions.read_json_list(state_dir / "decisions.json")
        for key, value in row.items()
        if isinstance(value, str)
        and (key == "route_receipt" or re.fullmatch(r"review[\w-]*_receipt", key))
        and row.get("acknowledged" if key == "route_receipt" else "review_acknowledged")
        is None
    }


_SUMMARY = "h-garden-esc-recurrence-"
_SINGLE = "h-garden-esc-review-"
_SINGLE_TITLE = "Class-Level Architecture Finding"


def _superseded_single(item: Handoff, summarized: bool) -> bool:
    """A per-finding class review is covered once its division has a summary."""
    return summarized and item.id.startswith(_SINGLE) and item.title == _SINGLE_TITLE


def _should_archive_handoff(
    item: Handoff, ctx: _HandoffPruneContext, *, summarized: bool = False
) -> bool:
    if item.id in ctx.deps:
        return False
    if item.done is not None:
        return item.id not in ctx.awaited
    if (item.division, item.id) in ctx.linked:
        return False
    if item.id in ctx.obsolete or _superseded_single(item, summarized):
        return True
    if item.standing or item.id.startswith("garden-sprawl-"):
        return False
    anchor = item.delivered if item.delivered is not None else item.created
    return (ctx.now - anchor) >= ctx.policy.retention_seconds


def _apply_handoff_prune(path: Path, ctx: _HandoffPruneContext) -> tuple[int, int]:
    archived_rows: list[JsonObject] = []
    kept_rows: list[JsonObject] = []
    kept_count = 0
    with ctx.policy.write_lock(path):
        rows = divisions.read_json_list(path)
        summarized = any(
            str(raw.get("id") or "").startswith(_SUMMARY) and raw.get("done") is None
            for raw in rows
        )
        for raw in rows:
            item = decode_handoff(raw)
            out_of_scope = (
                item is None
                or item.id in ctx.moving_ids
                or (ctx.allowed is not None and item.division not in ctx.allowed)
            )
            if out_of_scope or item is None:
                kept_rows.append(raw)
                continue
            if _should_archive_handoff(item, ctx, summarized=summarized):
                archived_rows.append(raw)
            else:
                kept_rows.append(raw)
                kept_count += 1
        if archived_rows and not ctx.policy.dry_run:
            stem = f"inbox-{path.stem}" if path.parent.name == "inbox" else path.stem
            garden_prune_decisions.append_archive(
                ctx.archive_root / f"{stem}.jsonl", archived_rows, ctx.now
            )
            divisions.write_json_list(path, kept_rows)
    return len(archived_rows), kept_count


def prune_handoffs(
    state_dir: Path,
    now: float,
    policy: PrunePolicy,
    allowed: frozenset[str] | None,
    linked: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[int, int]:
    """Archive completed, obsolete, and stale non-standing handoffs."""
    root = state_dir / "handoffs"
    if not root.is_dir():
        return 0, 0
    obsolete = wake.obsolete_decision_receipts(state_dir)
    archived_count = 0
    kept_count = 0
    with policy.write_lock(root / "queues"):
        migration = Migration(root)
        moving_ids: set[str] = (
            journal_ids(migration.pending()) if migration.journal.exists() else set()
        )
        files = handoff_queue_files(root)
        ctx = _HandoffPruneContext(
            state_dir / "archive" / "handoffs",
            now,
            policy,
            allowed,
            obsolete | garden_prune_decisions.spent_deliveries(files),
            linked,
            _open_handoff_dependencies(files),
            _awaited_receipts(state_dir),
            moving_ids,
        )
        for path in files:
            a_count, k_count = _apply_handoff_prune(path, ctx)
            archived_count += a_count
            kept_count += k_count
    return archived_count, kept_count
