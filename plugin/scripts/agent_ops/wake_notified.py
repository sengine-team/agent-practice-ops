"""Locked atomic storage and rollback for per-queue inbox wake watermarks."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import handoffs
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from pathlib import Path


from agent_ops.wake_pointer_files import file_lock as _lock
from agent_ops.wake_pointer_files import notified_mark as notified_mark
from agent_ops.wake_pointer_files import paused_holds as paused_holds
from agent_ops.wake_pointer_files import pointer_lock as pointer_lock
from agent_ops.wake_pointer_files import pointer_mark as pointer_mark
from agent_ops.wake_pointer_files import pointer_queues as pointer_queues
from agent_ops.wake_pointer_files import pointer_request as pointer_request
from agent_ops.wake_pointer_files import write_atomic as write_atomic


def _batch_num(raw: object) -> int:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def notified_batches(recipient: str, state_dir: Path | None = None) -> dict[str, int]:
    """Map previously notified inbox IDs to their wake batch number (0 for legacy)."""
    return {
        k: _batch_num(r.get("batch"))
        for r in read_rows(notified_mark(recipient, state_dir))
        if isinstance(k := r.get("id"), str) and k
    }


def notified_ids(
    recipient: str, items: Sequence[handoffs.Handoff], state_dir: Path | None = None
) -> set[str]:
    """Read the canonical watermark and any legacy watermarks for these inbox rows."""
    canonical = notified_mark(recipient, state_dir)
    paths = {canonical}
    for queue in {recipient, *(item.division for item in items)}:
        if "/" not in queue:
            paths.add(canonical.with_name(f"{queue}.notified"))
    return {
        k
        for path in paths
        for row in read_rows(path)
        if isinstance(k := row.get("id"), str) and k
    }


def record_notified(
    recipient: str,
    unread_ids: Iterable[str],
    new_ids: Iterable[str],
    state_dir: Path | None = None,
) -> tuple[int, dict[str, int]]:
    """Persist notified inbox IDs while advancing the batch for ``new_ids``."""
    path = notified_mark(recipient, state_dir)
    unread_set, fresh = set(unread_ids), set(new_ids)
    with _lock(path):
        prior = notified_batches(recipient, state_dir)
        nxt = max(prior.values(), default=0) + int(bool(fresh))
        rows: list[dict[str, object]] = [
            {"id": k, "batch": nxt if k in fresh else prior[k]}
            for k in sorted(unread_set)
            if k in fresh or k in prior
        ]
        write_atomic(path, json.dumps(rows, indent=2) + "\n")
    return nxt, prior


def rollback_notified(
    recipient: str,
    failed_batch: int,
    new_ids: Iterable[str],
    prior: dict[str, int],
    state_dir: Path | None = None,
) -> None:
    """Undo a pre-recorded wake batch when delivering its pointer fails."""
    path = notified_mark(recipient, state_dir)
    reverted = set(new_ids)
    with _lock(path):
        cur = notified_batches(recipient, state_dir)
        rebased = {
            k: (prior.get(k) if k in reverted and b == failed_batch else b)
            for k, b in sorted(cur.items())
        }
        rows: list[dict[str, object]] = [
            {"id": k, "batch": b} for k, b in rebased.items() if b is not None
        ]
        write_atomic(path, json.dumps(rows, indent=2) + "\n")


def keep_mark(path: Path, text: str) -> None:
    """Write a mark only when it changes, so its age shows how long it was owed."""
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        write_atomic(path, text)


def forget_notified(recipient: str, ids: Iterable[str]) -> None:
    """Make ``ids`` unannounced again after a pointer that started no turn."""
    canonical = handoffs.canonical_division(recipient, allow_desk=True)
    path, gone = notified_mark(canonical), set(ids)
    with _lock(path):
        kept = notified_batches(canonical)
        rows = [{"id": k, "batch": b} for k, b in kept.items() if k not in gone]
        if len(rows) != len(kept):
            write_atomic(path, json.dumps(rows, indent=2) + "\n")


def prompt_with_watermark(
    recipient: str,
    new_ids: Sequence[str],
    send_fn: Callable[[], str],
    *,
    unread_ids: Iterable[str] | None = None,
) -> str:
    """Record wake watermark before prompting, rolling back if sending fails."""
    canonical = handoffs.canonical_division(recipient, allow_desk=True)
    all_unread = (
        [
            i.id
            for i in handoffs.list_handoffs(canonical, inbox=True)
            if i.delivered is None
        ]
        if unread_ids is None
        else list(unread_ids)
    )
    batch, prior = record_notified(canonical, (*all_unread, *new_ids), new_ids)
    try:
        error = send_fn()
    except BaseException:
        rollback_notified(canonical, batch, new_ids, prior)
        raise
    if error:
        rollback_notified(canonical, batch, new_ids, prior)
    return error


def read_rows(path: Path) -> list[JsonObject]:
    try:
        raw: object = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=JsonObject
        )
    except (OSError, ValueError):
        return []
    return [row for row in raw if isinstance(row, JsonObject)] if is_list(raw) else []
