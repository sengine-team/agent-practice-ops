"""Remove dead-PID temp directories, lock files, and sockets under fast_tmp/agent-ops."""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_PID_NAME = re.compile(r"^(\d+)(?:\.(?:lock|sock|pid))?$")


@dataclass(frozen=True)
class TmpCleanup:
    """Preview or apply result for dead-PID temp cleanup."""

    removed: tuple[Path, ...] = ()
    skipped_live: int = 0
    skipped_unknown: int = 0


def pid_alive(pid: int) -> bool:
    """Return whether ``pid`` still exists. Permission errors count as alive."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except OSError:
        return None


def owning_pid(path: Path) -> int | None:
    """Return a PID named by the path or stored as its only integer content."""
    match = _PID_NAME.fullmatch(path.name)
    if match is not None:
        return int(match.group(1))
    st = _lstat(path)
    if st is None or not stat.S_ISREG(st.st_mode) or st.st_size > 32:
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None
    return int(text) if text.isdigit() else None


def _remove_tree(path: Path) -> None:
    if path.is_symlink() or not path.exists():
        path.unlink(missing_ok=True)
        return
    if path.is_dir():
        for child in sorted(path.iterdir(), reverse=True):
            _remove_tree(child)
        path.rmdir()
        return
    path.unlink(missing_ok=True)


def _classify(path: Path) -> str:
    pid = owning_pid(path)
    if pid is None:
        return "unknown"
    return "live" if pid_alive(pid) else "dead"


def clean_dead_tmp(root: Path, *, dry_run: bool) -> TmpCleanup:
    """Remove dead-PID entries under ``root`` and leave live or unknown PIDs."""
    st = _lstat(root)
    if st is None or not stat.S_ISDIR(st.st_mode) or root.is_symlink():
        return TmpCleanup()
    removed: list[Path] = []
    skipped_live = 0
    skipped_unknown = 0
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return TmpCleanup()
    for entry in entries:
        kind = _classify(entry)
        if kind == "live":
            skipped_live += 1
            continue
        if kind == "unknown":
            skipped_unknown += 1
            continue
        removed.append(entry)
        if not dry_run:
            _remove_tree(entry)
    return TmpCleanup(tuple(removed), skipped_live, skipped_unknown)
