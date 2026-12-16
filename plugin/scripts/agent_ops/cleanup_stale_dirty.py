"""Stale >48h dirty-worktree age verification using NUL porcelain and index timestamps."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_ops.commands import Runner

ABANDONED_DIRTY_AGE_S = 48.0 * 3600.0


def _stat_newer(path: Path, cutoff: float, *, follow: bool = False) -> bool:
    st = path.stat() if follow else path.lstat()
    return max(st.st_mtime, st.st_ctime) >= cutoff


def _parse_porcelain_z(raw: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    tokens = raw.split("\0")
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        idx += 1
        if not tok:
            continue
        xy, path = tok[:2], tok[3:]
        if not path:
            continue
        entries.append((xy, path))
        if (xy[0] in "RC" or xy[1] in "RC") and idx < len(tokens):
            if old := tokens[idx]:
                entries.append(("D ", old))
            idx += 1
    return entries


def _entry_newer(worktree: Path, xy: str, rel: str, cutoff: float) -> bool:
    path = worktree / rel
    try:
        if not (path.exists() or path.is_symlink()):
            return True if "D" not in xy else _stat_newer(path.parent, cutoff)
        if _stat_newer(path, cutoff):
            return True
        return (
            path.is_dir()
            and not path.is_symlink()
            and any(_stat_newer(sub, cutoff) for sub in path.rglob("*"))
        )
    except OSError:
        return True


def _index_newer(git: Runner, worktree: Path, cutoff: float) -> bool:
    res = git(["-C", str(worktree), "rev-parse", "--git-path", "index"])
    raw = res.stdout.strip()
    if res.returncode != 0 or not raw:
        return True
    idx = Path(raw)
    idx_path = idx if idx.is_absolute() else worktree / idx
    try:
        return idx_path.exists() and _stat_newer(idx_path, cutoff)
    except OSError:
        return True


def is_stale_dirty(
    git: Runner, worktree: Path, created_at: float | None, now: float
) -> bool:
    """True when worktree, index, record creation, and every dirty path are older than 48h."""
    cutoff = now - ABANDONED_DIRTY_AGE_S
    if created_at is not None and created_at >= cutoff:
        return False
    try:
        if _stat_newer(worktree, cutoff, follow=True):
            return False
    except OSError:
        return False
    if _index_newer(git, worktree, cutoff):
        return False
    status = git(
        ["--no-optional-locks", "-C", str(worktree), "status", "--porcelain", "-z"]
    )
    entries = _parse_porcelain_z(status.stdout) if status.returncode == 0 else []
    if not entries:
        return False
    return not any(_entry_newer(worktree, xy, rel, cutoff) for xy, rel in entries)
