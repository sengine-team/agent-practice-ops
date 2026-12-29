"""The ignored files a worktree holds that its archive must add by name."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

# Ignored folders and files that a build or tool writes again.
_CACHE_DIRS = frozenset(
    {
        ".basedpyright",
        ".cache",
        ".gradle",
        ".hypothesis",
        ".import_linter_cache",
        ".mypy_cache",
        ".next",
        ".nox",
        ".parcel-cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".turbo",
        ".uv-cache",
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
_CACHE_FILES = (".pyc", ".pyo", ".coverage", ".DS_Store")
# The most that ignored, never tracked files may add to an archive ref.
LIMIT = 10_000_000
_NAMED = 50


def _listed(worktree: str, *args: str) -> list[bytes] | None:
    """The names git prints for ``args``, as bytes; None when it fails."""
    listed = subprocess.run(
        ["git", "-C", worktree, *args, "-z"],
        capture_output=True,
        check=False,
        timeout=120,
    )
    if listed.returncode != 0:
        return None
    return [name for name in listed.stdout.split(b"\0") if name]


def _is_cache(name: bytes) -> bool:
    path = Path(os.fsdecode(name))
    folders = path.parts[:-1]
    return path.name.endswith(_CACHE_FILES) or any(
        part in _CACHE_DIRS or part.endswith(".egg-info") for part in folders
    )


def _tracked(
    root: Path, names: list[bytes], staged: list[bytes]
) -> tuple[list[bytes], list[bytes]]:
    """Ignored files the index names: those to add, and those that cannot be.

    A missing file that matches the commit is archived as a deletion. A file
    behind a symlinked folder that leads out of the tree survives the removal,
    so it is in neither list.
    """
    add, cannot = list[bytes](), list[bytes]()
    changed = frozenset(staged)
    for name in names:
        path = root / os.fsdecode(name)
        parents = Path(os.fsdecode(name)).parents[:-1]
        if not os.path.lexists(path):
            if name in changed:
                cannot.append(name)
        elif any((root / parent).is_symlink() for parent in parents):
            if path.parent.resolve().is_relative_to(root.resolve()):
                cannot.append(name)
        elif path.is_dir() and not path.is_symlink():
            cannot.append(name)
        else:
            add.append(name)
    return add, cannot


def _untracked(root: Path, names: list[bytes]) -> tuple[list[bytes], list[bytes]]:
    """Ignored files never tracked, outside caches: to add, or too big to add."""
    # git names a nested repository as a folder; that check keeps the tree.
    kept = [n for n in names if not n.endswith(b"/") and not _is_cache(n)]
    if sum((root / os.fsdecode(n)).lstat().st_size for n in kept) > LIMIT:
        return [], kept
    return kept, []


def _forced(worktree: str) -> tuple[list[bytes], list[bytes], list[bytes]] | None:
    """Tracked and untracked files to add by name, and those that cannot be.

    None when git cannot list them.
    """
    ignored = ("ls-files", "-i", "--exclude-standard")
    tracked = _listed(worktree, *ignored, "-c")
    others = _listed(worktree, *ignored, "-o")
    staged = _listed(worktree, "diff", "--cached", "--name-only", "--no-renames")
    if tracked is None or others is None or staged is None:
        return None
    root = Path(worktree)
    add, cannot = _tracked(root, tracked, staged)
    extra, too_big = _untracked(root, others)
    return add, extra, cannot + too_big


def _names(found: list[bytes]) -> str:
    shown = [name.decode("utf-8", "backslashreplace") for name in found[:_NAMED]]
    more = f" and {len(found) - _NAMED} more" if len(found) > _NAMED else ""
    return ", ".join(shown) + more


def unsaved_note(worktree: str) -> str:
    """Name the ignored files that keep this tree from being archived."""
    found = _forced(worktree)
    if found is None or not found[2]:
        return ""
    return f": cannot archive ignored files {_names(found[2])}"


def saved_list(worktree: str) -> str:
    """Name the never tracked files an archive of this tree holds."""
    found = _forced(worktree)
    if found is None or not found[1]:
        return ""
    return f"Including ignored files: {_names(found[1])}"


def add_forced(worktree: str, env: dict[str, str]) -> bool:
    """Add ignored files the index names, which ``add -A`` skips when uncommitted.

    Names are bytes and go to git on stdin: they need not be UTF-8, and a long
    list does not fit on a command line. False when any cannot be added.
    """
    found = _forced(worktree)
    if found is None or found[2]:
        return False
    names = found[0] + found[1]
    if not names:
        return True
    source = ["--pathspec-from-file=-", "--pathspec-file-nul"]
    added = subprocess.run(
        ["git", "-C", worktree, "--literal-pathspecs", "add", "-f", *source],
        input=b"\0".join(names),
        capture_output=True,
        check=False,
        env=env,
        timeout=120,
    )
    return added.returncode == 0
