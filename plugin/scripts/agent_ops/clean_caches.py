"""Rules over ignored files: which a tool writes again, and which are largest."""

from __future__ import annotations

from collections import Counter
from functools import cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_FOLDERS = frozenset(
    {
        ".basedpyright",
        ".cache",
        ".ci-cache",
        ".complexipy_cache",
        ".gradle",
        ".hypothesis",
        ".import_linter_cache",
        ".mypy_cache",
        ".next",
        ".nox",
        ".parcel-cache",
        ".pnpm-store",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".turbo",
        ".uv-cache",
        ".uv-proof-cache",
        ".venv",
        "__pycache__",
        "build",
        "coverage",
        "dist",
        "htmlcov",
        "node_modules",
        "target",
        "venv",
    }
)
_FILES = (".pyc", ".pyo", ".coverage", ".DS_Store")
# The docs tool and docgraph keep an index and session files that are rebuilt.
# Hand-written files, cleanup backups and promotion records can sit beside them,
# so only these exact names, directly inside either folder, are skipped.
_INDEXED = frozenset({".agent-practice-docs", ".docgraph"})
_REBUILT = frozenset(
    {
        ".gitignore",
        "index.db",
        "index.db-journal",
        "index.db-shm",
        "index.db-wal",
        "index.db.build-lock.sqlite",
        "index.db.build-lock.sqlite-journal",
        "session-baseline.json",
        "session-start-sha",
    }
)
# https://bford.info/cachedir/
_TAG = b"Signature: 8a477f597d28d172789f06886806bc55"
# Skipped folders that may also hold hand-written files, so notices name them.
_NAMED = frozenset({"build", "dist"})
_LARGEST = 5


def _tagged(folder: Path) -> bool:
    try:
        with (folder / "CACHEDIR.TAG").open("rb") as tag:
            return tag.read(len(_TAG)) == _TAG
    except OSError:
        return False


def checker(root: Path) -> Callable[[Path], bool]:
    """A test for one listing of ``root``: is this relative path rebuildable?"""
    tagged = cache(_tagged)

    def is_cache(path: Path) -> bool:
        folders = path.parts[:-1]
        if not _INDEXED.isdisjoint(folders):
            return folders[-1] in _INDEXED and path.name in _REBUILT
        return (
            path.name.endswith(_FILES)
            or any(p in _FOLDERS or p.endswith(".egg-info") for p in folders)
            or any(tagged(root / parent) for parent in path.parents[:-1])
        )

    return is_cache


def named_folder(path: Path) -> str:
    """The ``build`` or ``dist`` folder that holds a skipped path; else empty."""
    for depth, part in enumerate(path.parts[:-1]):
        if part in _NAMED:
            return "/".join(path.parts[: depth + 1]) + "/"
    return ""


def largest(sizes: list[tuple[bytes, int]], most_files: int) -> list[bytes]:
    """The top-level files and folders that hold the most bytes, then files."""
    bytes_held, files_held = Counter[bytes](), Counter[bytes]()
    for name, size in sizes:
        top, slash, _ = name.partition(b"/")
        bytes_held[top + slash] += size
        files_held[top + slash] += 1
    if len(sizes) > most_files:
        return [name for name, _ in files_held.most_common(_LARGEST)]
    return [name for name, _ in bytes_held.most_common(_LARGEST)]
