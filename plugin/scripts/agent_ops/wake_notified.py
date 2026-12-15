"""Locked atomic storage and rollback for per-queue inbox wake watermarks."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import handoffs, wake_scan

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Sequence


def notified_mark(recipient: str, state_dir: Path | None = None) -> Path:
    canonical = handoffs.canonical_division(recipient, allow_desk=True)
    folder = handoffs.handoffs_dir(state_dir) / "pointers"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{canonical}.notified"


@contextmanager
def _notified_lock(path: Path) -> Generator[None]:
    lock_path = path.with_suffix(".notified.lock")
    with lock_path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _write_rows_atomic(path: Path, rows: list[dict[str, object]]) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            _ = handle.write(json.dumps(rows, indent=2) + "\n")
        _ = tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _batch_num(raw: object) -> int:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def notified_batches(recipient: str, state_dir: Path | None = None) -> dict[str, int]:
    """Map previously notified inbox IDs to their wake batch number (0 for legacy)."""
    return {
        k: _batch_num(r.get("batch"))
        for r in wake_scan.read_rows(notified_mark(recipient, state_dir))
        if isinstance(k := r.get("id"), str) and k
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
    with _notified_lock(path):
        prior = notified_batches(recipient, state_dir)
        nxt = max(prior.values(), default=0) + int(bool(fresh))
        rows: list[dict[str, object]] = [
            {"id": k, "batch": nxt if k in fresh else prior[k]}
            for k in sorted(unread_set)
            if k in fresh or k in prior
        ]
        _write_rows_atomic(path, rows)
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
    with _notified_lock(path):
        cur = notified_batches(recipient, state_dir)
        rebased = {
            k: (prior.get(k) if k in reverted and b == failed_batch else b)
            for k, b in sorted(cur.items())
        }
        rows: list[dict[str, object]] = [
            {"id": k, "batch": b} for k, b in rebased.items() if b is not None
        ]
        _write_rows_atomic(path, rows)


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
