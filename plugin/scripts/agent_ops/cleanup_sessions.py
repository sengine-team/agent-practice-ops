"""Conservative retention cleaner for old host-agent logs and caches."""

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
_SUFFIXES = frozenset({".jsonl", ".json", ".log", ".txt", ".cache"})


@dataclass(frozen=True)
class SessionCleanup:
    """Host session files previewed or removed."""

    removed: tuple[Path, ...] = ()
    kept: int = 0


def _old_file(path: Path, cutoff: float) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    if path.suffix.lower() not in _SUFFIXES:
        return False
    try:
        return path.stat().st_mtime < cutoff
    except OSError:
        return False


def _walk_files(root: Path) -> list[Path]:
    found: list[Path] = []
    if not root.is_dir() or root.is_symlink():
        return found
    for path in root.rglob("*"):
        if path.is_symlink():
            continue
        found.append(path)
    return found


def clean_host_sessions(
    *,
    retention_days: float,
    apply: bool,
    home: Path,
) -> SessionCleanup:
    """Preview or delete old host logs and caches. Recent files stay."""
    cutoff = time.time() - max(0.0, retention_days) * 86400.0
    removed: list[Path] = []
    kept = 0
    for host, folders in _HOST_DIRS.items():
        base = home / host
        for folder in folders:
            for path in _walk_files(base / folder):
                if not _old_file(path, cutoff):
                    kept += 1
                    continue
                removed.append(path)
                if apply:
                    path.unlink(missing_ok=True)
    return SessionCleanup(tuple(removed), kept)
