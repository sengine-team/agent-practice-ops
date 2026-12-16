"""Stale >48h dirty-worktree and post-evidence edit checks via NUL porcelain."""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_ops.commands import Runner

ABANDONED_DIRTY_AGE_S = 48.0 * 3600.0


def _stat_after(path: Path, max_ts: float, *, follow: bool = False) -> bool:
    st = path.stat() if follow else path.lstat()
    return max(st.st_mtime, st.st_ctime) > max_ts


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


def _entry_after(worktree: Path, xy: str, rel: str, max_ts: float) -> bool:
    path = worktree / rel
    try:
        if not (path.exists() or path.is_symlink()):
            return True if "D" not in xy else _stat_after(path.parent, max_ts)
        if _stat_after(path, max_ts):
            return True
        return (
            path.is_dir()
            and not path.is_symlink()
            and any(_stat_after(sub, max_ts) for sub in path.rglob("*"))
        )
    except OSError:
        return True


def _index_after(git: Runner, worktree: Path, max_ts: float) -> bool:
    res = git(["-C", str(worktree), "rev-parse", "--git-path", "index"])
    raw = res.stdout.strip()
    if res.returncode != 0 or not raw:
        return True
    idx = Path(raw)
    idx_path = idx if idx.is_absolute() else worktree / idx
    try:
        return idx_path.exists() and _stat_after(idx_path, max_ts)
    except OSError:
        return True


def _dirty_entries(git: Runner, worktree: Path) -> list[tuple[str, str]] | None:
    status = git(
        [
            "--no-optional-locks",
            "-C",
            str(worktree),
            "status",
            "--porcelain",
            "-z",
            "--untracked-files=all",
        ]
    )
    if status.returncode != 0:
        return None
    return _parse_porcelain_z(status.stdout)


def _tree_touched_after(
    git: Runner, worktree: Path, entries: list[tuple[str, str]], max_ts: float
) -> bool:
    try:
        if _stat_after(worktree, max_ts, follow=True):
            return True
    except OSError:
        return True
    if _index_after(git, worktree, max_ts):
        return True
    return any(_entry_after(worktree, xy, rel, max_ts) for xy, rel in entries)


def has_newer_dirty_edits(git: Runner, worktree: Path, max_ts: float) -> bool:
    """True when ``worktree`` has dirty edits newer than ``max_ts``, or fails inspection."""
    if not math.isfinite(max_ts):
        return True
    entries = _dirty_entries(git, worktree)
    if entries is None:
        return True
    if not entries:
        return False
    return _tree_touched_after(git, worktree, entries, max_ts)


def is_stale_dirty(
    git: Runner,
    worktree: Path,
    created_at: float,
    abandoned_at: float,
    now: float,
) -> bool:
    """True when dirty worktree was explicitly abandoned >48h ago with no newer edits."""
    age_cutoff = now - ABANDONED_DIRTY_AGE_S
    valid_ts = (
        all(math.isfinite(ts) for ts in (created_at, abandoned_at, now))
        and created_at <= abandoned_at <= now
        and abandoned_at < age_cutoff
        and created_at < age_cutoff
    )
    if not valid_ts:
        return False
    entries = _dirty_entries(git, worktree)
    return bool(entries) and not _tree_touched_after(
        git, worktree, entries, abandoned_at
    )
