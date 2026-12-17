"""Locked atomic storage and rollback for per-queue inbox wake watermarks."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import handoffs
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Sequence
    from contextlib import AbstractContextManager


def _pointer_dir(state_dir: Path | None) -> Path:
    folder = handoffs.handoffs_dir(state_dir) / "pointers"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def pointer_mark(recipient: str, state_dir: Path | None = None) -> Path:
    """Return the file that marks ``recipient`` as owed one desk pointer."""
    return _pointer_dir(state_dir) / f"{recipient}.pointer"


def pointer_request(mark: Path) -> tuple[str | None, str]:
    try:
        target, _, realert = mark.read_text(encoding="utf-8").strip().partition("\n")
    except FileNotFoundError:
        return None, ""
    return target, realert


def pointer_queues() -> dict[str, str]:
    """Map each queue still owed one desk pointer to the desk's agent name."""
    return {
        mark.stem: target
        for mark in sorted(_pointer_dir(None).glob("*.pointer"))
        if (target := pointer_request(mark)[0]) is not None
    }


def notified_mark(recipient: str, state_dir: Path | None = None) -> Path:
    canonical = handoffs.canonical_division(recipient, allow_desk=True)
    return _pointer_dir(state_dir) / f"{canonical}.notified"


@contextmanager
def _lock(path: Path) -> Generator[None]:
    lock_path = path.with_name(f"{path.name}.lock")
    with lock_path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def pointer_lock(
    recipient: str, state_dir: Path | None = None
) -> AbstractContextManager[None]:
    return _lock(notified_mark(recipient, state_dir).with_suffix(".pointer"))


def write_atomic(path: Path, text: str) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            _ = handle.write(text)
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
