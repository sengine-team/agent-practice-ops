"""Fingerprint an installed plugin tree so it can be compared with the shipped one."""

from __future__ import annotations

import hashlib
import stat
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

SYMLINK = "symlink"
_SKIPPED_DIRS = frozenset({"__pycache__"})


def _file_digest(path: Path) -> str:
    if path.is_symlink():
        return SYMLINK
    mode = "x" if path.stat().st_mode & stat.S_IXUSR else "-"
    return f"{hashlib.sha256(path.read_bytes()).hexdigest()}:{mode}"


def tree_digest(root: Path) -> dict[str, str]:
    """Map each file under ``root`` to its SHA-256 and exec bit, skipping bytecode caches.

    A symlink maps to ``SYMLINK`` instead, so a tree holding one never matches.
    """
    digest: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if _SKIPPED_DIRS.intersection(rel.parts) or path.suffix == ".pyc":
            continue
        if path.is_symlink() or path.is_file():
            digest[rel.as_posix()] = _file_digest(path)
    return digest
