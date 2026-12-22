"""Require affirmative evidence before removing a recognized temporary path."""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import host_os

if TYPE_CHECKING:
    from collections.abc import Callable


def _walk_tree(
    path: Path,
    uid: int,
    dev: int,
    cutoff: float,
    git_safe: Callable[[Path], bool],
) -> dict[Path, int] | None:
    pending, checked = [path], dict[Path, int]()
    while pending:
        entry = pending.pop()
        st = entry.lstat()
        if st.st_uid != uid or st.st_dev != dev or st.st_ctime > cutoff:
            return None
        if entry.name == ".git" and (
            stat.S_IFMT(st.st_mode) not in {stat.S_IFDIR, stat.S_IFREG}
            or not git_safe(entry.parent)
        ):
            return None
        if stat.S_ISDIR(st.st_mode):
            pending.extend(entry.iterdir())
        checked[entry] = st.st_ctime_ns
    return checked


def tmp_eligible(
    path: Path,
    *,
    now: float,
    evidence: Callable[[Path], bool],
    git_safe: Callable[[Path], bool],
    confirm: Callable[[Path], bool] | None = None,
) -> bool:
    """Require an owned and aged tree and affirmative liveness and Git checks."""
    try:
        uid, cutoff = os.getuid(), now - 3600
        initial = path.lstat()
        pre_ok = (
            initial.st_uid == uid
            and initial.st_ctime <= cutoff
            and path.resolve(strict=True) == path
            and _mounts_clear(path)
            and evidence(path)
        )
        if not pre_ok:
            return False
        checked = _walk_tree(path, uid, initial.st_dev, cutoff, git_safe)
        post = confirm if confirm is not None else evidence
        return (
            checked is not None
            and _mounts_clear(path)
            and post(path)
            and all(p.lstat().st_ctime_ns == ns for p, ns in checked.items())
        )
    except (OSError, RuntimeError, ValueError, IndexError):
        return False


def _mounts_clear(path: Path) -> bool:
    if host_os.DARWIN:
        points = host_os.mount_points()
        return bool(points) and not any(p.is_relative_to(path) for p in points)
    table = Path("/proc/self/mountinfo").read_text(
        encoding="utf-8", errors="surrogateescape"
    )
    points = (row.split()[4] for row in table.splitlines())
    mounts = (
        re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), point) for point in points
    )
    return bool(table) and not any(Path(mount).is_relative_to(path) for mount in mounts)


@dataclass(frozen=True)
class TmpCleanResult:
    """Outcome of cleaning closed and orphaned pane tmpdirs."""

    removed: tuple[Path, ...] = ()
    retained: tuple[Path, ...] = ()
    errors: tuple[str, ...] = ()


def lstat_or_none(path: Path) -> os.stat_result | None:
    """Return ``path.lstat()`` or None when the path does not exist."""
    try:
        return path.lstat()
    except OSError:
        return None
