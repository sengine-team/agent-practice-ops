"""One queued dispatch request, and decoding the queue file's JSON into them."""

from __future__ import annotations

from dataclasses import fields
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.offload import gpu_need

if TYPE_CHECKING:
    from pathlib import Path

from agent_ops.dispatch_queue_entry import STALE_LAUNCH_S as STALE_LAUNCH_S
from agent_ops.dispatch_queue_entry import QueuedDispatch as QueuedDispatch
from agent_ops.dispatch_queue_entry import aged as aged
from agent_ops.dispatch_queue_entry import position as position

_TEXT_FIELDS = tuple(f.name for f in fields(QueuedDispatch) if f.type == "str")


class CorruptError(ValueError):
    """The queue file exists but is not a valid dispatch queue."""


def _texts(value: object, row_id: object) -> list[str]:
    if not is_list(value) or not all(isinstance(item, str) for item in value):
        raise CorruptError(f"queue row {row_id!r} has a bad field")
    return [str(item) for item in value]


def _entry(row: object) -> QueuedDispatch:
    if not isinstance(row, JsonObject):
        raise CorruptError("a queue row is not an object")
    texts = {key: row.get(key, "") for key in _TEXT_FIELDS}
    queued_at = row.get("queued_at")
    attempt = row.get("last_attempt_at", 0.0)
    env = row.get("env", JsonObject())
    pid, at = row.get("launching_pid", 0), row.get("launching_at", 0.0)
    if (
        not all(isinstance(value, str) for value in texts.values())
        or not _is_num(queued_at)
        or not _is_num(attempt)
        or not isinstance(env, JsonObject)
        or not (_is_int(pid) and _is_num(at))
    ):
        raise CorruptError(f"queue row {texts.get('id')!r} has a bad field")
    supersedes = row.get("supersedes", "")
    if isinstance(supersedes, str):
        supersedes = [supersedes] if supersedes else []
    return QueuedDispatch(
        **{k: str(v) for k, v in texts.items()},
        queued_at=float(queued_at),
        last_attempt_at=float(attempt),
        gpu=gpu_need(row.get("gpu")),
        env={k: v for k, v in env.items() if isinstance(v, str)},
        wait_briefed=row.get("wait_briefed") is True,
        priority=_rank(row.get("priority")),
        launching_pid=pid,
        launching_at=float(at),
        stale_briefed=row.get("stale_briefed") is True,
        design_required="design_required" in row,
        write_paths=tuple(_texts(row.get("write_paths", []), texts.get("id"))),
        plan=tuple(_texts(row.get("plan", []), texts.get("id"))),
        unit=tuple(_texts(row.get("unit", []), texts.get("id"))),
        supersedes=tuple(_texts(supersedes, texts.get("id"))),
        codex_config=_texts(row.get("codex_config", []), texts.get("id")),
    )


def _is_int(raw: object) -> TypeGuard[int]:
    return isinstance(raw, int) and not isinstance(raw, bool)


def _is_num(raw: object) -> TypeGuard[float | int]:
    return isinstance(raw, int | float) and not isinstance(raw, bool)


def _rank(raw: object) -> int:
    return raw if _is_int(raw) else 1


def parse(path: Path) -> tuple[list[QueuedDispatch], list[float]]:
    """Read pending entries and launch stamps."""
    queue, stamps, _ = parse_store(path)
    return queue, stamps


def parse_store(path: Path) -> tuple[list[QueuedDispatch], list[float], set[str]]:
    """Read the queue with its permanent single-admission receipts."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], [], set()
    except (OSError, UnicodeError) as exc:
        raise CorruptError(str(exc)) from exc
    raw = loads_object(text)
    if raw is None:
        raise CorruptError("not a dispatch queue object")
    rows = raw.get("queue", [])
    stamps = raw.get("launches", [])
    if not is_list(rows) or not is_list(stamps):
        raise CorruptError("not a dispatch queue object")
    launches = [float(t) for t in stamps if _is_num(t)]
    if len(launches) != len(stamps):
        raise CorruptError("not a dispatch queue object")
    receipts = set(_texts(raw.get("admissions", []), "admissions"))
    return list(map(_entry, rows)), launches, receipts
