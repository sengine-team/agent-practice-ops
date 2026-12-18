"""One queued dispatch request, and decoding the queue file's JSON into them."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, fields
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.offload import gpu_need

if TYPE_CHECKING:
    from pathlib import Path

STALE_LAUNCH_S = 600.0


@dataclass(frozen=True)
class QueuedDispatch:
    """One dispatch request waiting for a slot, with everything needed to launch it."""

    id: str
    queued_at: float
    repo: str
    task: str
    mode: str
    division: str
    kind: str = ""
    name: str = ""
    model: str = ""
    strength: str = ""
    effort: str = ""
    machine: str = ""
    workload: str = ""
    gpu: float = 0.0
    profile: str = ""
    permissions: str = ""
    reason: str = ""
    env: dict[str, str] = field(default_factory=dict[str, str])
    wait_briefed: bool = False
    priority: int = 1
    launching_pid: int = 0
    launching_at: float = 0.0
    stale_briefed: bool = False
    hold_reason: str = ""
    supersedes: str = ""
    design: str = ""
    scope: str = ""
    design_required: bool = False
    codex_config: list[str] = field(default_factory=list[str])

    def to_json(self) -> dict[str, object]:
        """Encode the row, preserving marker absence for legacy entries."""
        row: dict[str, object] = asdict(self)
        if not self.design_required:
            del row["design_required"]
        if not self.codex_config:
            del row["codex_config"]
        return row

    def stale(self, now: float) -> bool:
        """A launch mark whose process is gone or that outlived ``STALE_LAUNCH_S``."""
        if not self.launching_pid:
            return False
        try:
            os.kill(self.launching_pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        return now - self.launching_at > STALE_LAUNCH_S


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
    env = row.get("env", JsonObject())
    pid, at = row.get("launching_pid", 0), row.get("launching_at", 0.0)
    if (
        not all(isinstance(value, str) for value in texts.values())
        or not _is_num(queued_at)
        or not isinstance(env, JsonObject)
        or not (_is_int(pid) and _is_num(at))
    ):
        raise CorruptError(f"queue row {texts.get('id')!r} has a bad field")
    return QueuedDispatch(
        **{k: str(v) for k, v in texts.items()},
        queued_at=float(queued_at),
        gpu=gpu_need(row.get("gpu")),
        env={k: v for k, v in env.items() if isinstance(v, str)},
        wait_briefed=row.get("wait_briefed") is True,
        priority=_rank(row.get("priority")),
        launching_pid=pid,
        launching_at=float(at),
        stale_briefed=row.get("stale_briefed") is True,
        design_required="design_required" in row,
        codex_config=_texts(row.get("codex_config", []), texts.get("id")),
    )


def _is_int(raw: object) -> TypeGuard[int]:
    return isinstance(raw, int) and not isinstance(raw, bool)


def _is_num(raw: object) -> TypeGuard[float | int]:
    return isinstance(raw, int | float) and not isinstance(raw, bool)


def _rank(raw: object) -> int:
    return raw if _is_int(raw) else 1


def parse(path: Path) -> tuple[list[QueuedDispatch], list[float]]:
    """Return the queue and launch stamps; raise ``CorruptError`` on any bad part."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], []
    except (OSError, UnicodeError) as exc:
        raise CorruptError(str(exc)) from exc
    raw = loads_object(text)
    rows = raw.get("queue", []) if raw is not None else None
    stamps = raw.get("launches", []) if raw is not None else None
    if not is_list(rows) or not is_list(stamps) or not all(map(_is_num, stamps)):
        raise CorruptError("not a dispatch queue object")
    return [_entry(item) for item in rows], [float(t) for t in stamps if _is_num(t)]
