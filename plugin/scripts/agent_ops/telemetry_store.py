"""Six bounded raw segments on a dedicated, size-limited Linux volume."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.paths import state_dir

if TYPE_CHECKING:
    from collections.abc import Generator

from agent_ops.telemetry_files import LIMIT as _LIMIT
from agent_ops.telemetry_files import current_volume as _volume
from agent_ops.telemetry_files import volume_file as _file

_ACTIVE = "ops.jsonl"
_SLOTS = tuple(f"ops.{i}.jsonl" for i in range(5))
_LOCK = "writer.lock"
_HISTORY = "tick-days.json"
_TEMP = "tick-days.tmp"


def _names(folder: int) -> list[str]:
    with os.scandir(folder) as entries:
        return [entry.name for entry in entries]


@contextlib.contextmanager
def _locked(*, create: bool = False) -> Generator[int]:
    root = state_dir() / "telemetry"
    if root.resolve(strict=True) != root:
        raise ValueError("Telemetry requires a direct absolute directory")
    folder = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(folder)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("Need private 0700 telemetry directory")
        _volume(root, folder)
        with _file(folder, _LOCK, os.O_RDWR | (os.O_CREAT if create else 0)) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if set(_names(folder)) - {_ACTIVE, _LOCK, _HISTORY, _TEMP, *_SLOTS}:
                raise ValueError("Unexpected files in telemetry storage")
            yield folder
    finally:
        os.close(folder)


def append(row: dict[str, object]) -> None:
    row["boot_id"] = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    frame = b"\n" + json.dumps(row, separators=(",", ":")).encode() + b"\n"
    if len(frame) > 1024:
        return
    with _locked() as folder, _file(folder, _ACTIVE, os.O_APPEND | os.O_WRONLY) as fd:
        if os.fstat(fd).st_size + len(frame) <= _LIMIT:
            _ = os.write(fd, frame)


def _maintain(action: str) -> None:
    with _locked(create=action == "provision") as folder:
        names = _names(folder)
        for name in names:
            with _file(folder, name, os.O_RDONLY):
                pass
        if action == "rotate" and _ACTIVE in names:
            target = next((s for s in _SLOTS if s not in names), None)
            if not target:
                raise ValueError("All segment slots occupied")
            os.rename(_ACTIVE, target, src_dir_fd=folder, dst_dir_fd=folder)
        with _file(folder, _ACTIVE, os.O_CREAT | os.O_APPEND | os.O_WRONLY):
            pass


@contextlib.contextmanager
def _segments() -> Generator[tuple[int, ...]]:
    with _locked() as folder, contextlib.ExitStack() as stack:
        yield tuple(
            stack.enter_context(_file(folder, name, os.O_RDONLY))
            for name in _names(folder)
            if name in (_ACTIVE, *_SLOTS)
        )


def _frames(fds: tuple[int, ...] | None = None) -> Generator[bytes]:
    with _segments() if fds is None else contextlib.nullcontext(fds) as opened:
        for fd in opened:
            with os.fdopen(fd, "rb", closefd=False) as stream:
                yield from stream


def _existing(folder: int) -> bytes:
    if _HISTORY not in _names(folder):
        return b""
    with _file(folder, _HISTORY, os.O_RDONLY) as fd:
        return os.read(fd, _LIMIT)


def _costs() -> None:
    from datetime import UTC, datetime

    from agent_ops import cost_history

    with _locked() as folder:
        prior = _existing(folder)
    summary = cost_history.update(prior, datetime.now(UTC))
    report = cost_history.ranked(summary)
    data = json.dumps(summary, sort_keys=True, separators=(",", ":")).encode()
    if len(data) > 15 * 1024**2:
        raise ValueError("tick history overflow")
    if data != prior:
        with _locked() as folder:
            if prior != _existing(folder):
                raise ValueError("tick history changed during collection")
            with _file(folder, _TEMP, os.O_CREAT | os.O_WRONLY) as fd:
                os.ftruncate(fd, 0)
                if os.write(fd, data) != len(data):
                    raise OSError("incomplete tick summary")
                os.fsync(fd)
            os.replace(_TEMP, _HISTORY, src_dir_fd=folder, dst_dir_fd=folder)
    print(json.dumps(report, sort_keys=True))


def command(action: str, accounting: Path | None = None) -> int:
    try:
        if action == "costs":
            if accounting is not None:
                raise ValueError("costs reads the local tick journal")
            _costs()
        elif action == "ticks":
            from agent_ops.tick_cost import tick_cost

            if accounting is None:
                raise ValueError("Supply --accounting with journalctl -o cat output")
            with accounting.open("rb") as stream:
                print(json.dumps(tick_cost(stream), sort_keys=True))
        elif action == "services":
            from agent_ops.telemetry_service import services

            if accounting is None:
                raise ValueError("Supply --accounting with exported systemd JSONL")
            print(json.dumps(services(accounting), sort_keys=True))
        elif action == "report":
            from agent_ops.native_reports import telemetry
            from agent_ops.ops_telemetry import OPERATIONS, SOURCES
            from agent_ops.telemetry_report import report

            with _segments() as fds:
                result = telemetry(fds, OPERATIONS, SOURCES)
                if result is None:
                    result = report(_frames(fds))
            print(json.dumps(result, sort_keys=True))
        elif action in ("provision", "rotate"):
            _maintain(action)
        else:
            raise ValueError("Invalid telemetry operation")
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0
