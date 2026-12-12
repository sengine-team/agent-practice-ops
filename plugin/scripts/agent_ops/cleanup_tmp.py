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
    removed: tuple[Path, ...] = ()


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        return True
    return True


def owning_pid(path: Path) -> int | None:
    match = _PID_NAME.fullmatch(path.name)
    if match is not None:
        return int(match.group(1))
    try:
        st = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > 32:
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


def clean_dead_tmp(root: Path, *, dry_run: bool) -> TmpCleanup:
    try:
        st = root.lstat()
    except OSError:
        return TmpCleanup()
    if not stat.S_ISDIR(st.st_mode) or root.is_symlink():
        return TmpCleanup()
    removed: list[Path] = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return TmpCleanup()
    for entry in entries:
        pid = owning_pid(entry)
        if pid is None or pid_alive(pid):
            continue
        removed.append(entry)
        if dry_run:
            continue
        try:
            _remove_tree(entry)
        except OSError:
            removed.pop()
    return TmpCleanup(tuple(removed))
