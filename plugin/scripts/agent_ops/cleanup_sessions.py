from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_HOST_DIRS: dict[str, tuple[str, ...]] = {
    ".claude": ("projects", "logs", "cache", "debug"),
    ".codex": ("sessions", "log", "logs", "cache"),
    ".grok": ("sessions", "logs", "cache"),
    ".gemini": ("antigravity-cli", "logs", "cache"),
}
_LOG_SUFFIXES = frozenset({".jsonl", ".log", ".cache"})
_CACHE_SUFFIXES = frozenset({".jsonl", ".json", ".log", ".txt", ".cache"})
_CACHE_DIRS = frozenset({"logs", "log", "cache", "debug"})


@dataclass(frozen=True)
class SessionCleanup:
    removed: tuple[Path, ...] = ()


def _old_file(path: Path, cutoff: float, *, cache: bool) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    allowed = _CACHE_SUFFIXES if cache else _LOG_SUFFIXES
    if path.suffix.lower() not in allowed:
        return False
    try:
        return path.stat().st_mtime < cutoff
    except OSError:
        return False


def _unlink(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def _collect(
    root: Path, cutoff: float, *, cache: bool, apply: bool, removed: list[Path]
) -> None:
    for path in root.rglob("*"):
        if path.is_symlink() or not _old_file(path, cutoff, cache=cache):
            continue
        removed.append(path)
        if apply and not _unlink(path):
            removed.pop()


def clean_host_sessions(
    *, retention_days: float, apply: bool, home: Path
) -> SessionCleanup:
    cutoff = time.time() - max(0.0, retention_days) * 86400.0
    removed: list[Path] = []
    for host, folders in _HOST_DIRS.items():
        for folder in folders:
            root = home / host / folder
            if root.is_dir() and not root.is_symlink():
                _collect(
                    root,
                    cutoff,
                    cache=folder in _CACHE_DIRS,
                    apply=apply,
                    removed=removed,
                )
    return SessionCleanup(tuple(removed))
