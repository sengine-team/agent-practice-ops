"""The ignored files a worktree holds that its archive must add by name."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import NamedTuple

from agent_ops import clean_caches

# The most that ignored, never tracked files may add to an archive ref. The
# count keeps one sweep well inside the cleanup service's time limit.
LIMIT = 10_000_000
FILES = 20_000
_NAMED = 50


class _Found(NamedTuple):
    """What an archive must add by name, and what stops or escapes it."""

    add: list[bytes]
    ignored: list[bytes]
    cannot: list[bytes]
    largest: list[bytes]
    skipped: list[str]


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


def _readable(path: Path) -> bool:
    return path.is_symlink() or os.access(path, os.R_OK)


def _untracked(
    root: Path, names: list[bytes]
) -> tuple[list[bytes], list[bytes], list[str]]:
    """Ignored files never tracked: to add, largest if over a cap, and skipped."""
    is_cache = clean_caches.checker(root)
    kept, skipped = list[bytes](), set[str]()
    for name in names:
        path = Path(os.fsdecode(name))
        if name.endswith(b"/"):  # a nested repository; that check keeps the tree
            continue
        if is_cache(path):
            skipped.add(clean_caches.named_folder(path))
        else:
            kept.append(name)
    sizes = [(n, (root / os.fsdecode(n)).lstat().st_size) for n in kept]
    over = len(kept) > FILES or sum(size for _, size in sizes) > LIMIT
    largest = clean_caches.largest(sizes, FILES) if over else []
    return ([] if over else kept), largest, sorted(skipped - {""})


def _to_add(worktree: str) -> _Found | None:
    """Sort the files an archive must add by name. None when git cannot list them."""
    ignored = ("ls-files", "-i", "--exclude-standard")
    tracked = _listed(worktree, *ignored, "-c")
    others = _listed(worktree, *ignored, "-o")
    staged = _listed(worktree, "diff", "--cached", "--name-only", "--no-renames")
    if tracked is None or others is None or staged is None:
        return None
    root = Path(worktree)
    add, cannot = _tracked(root, tracked, staged)
    extra, largest, skipped = _untracked(root, others)
    return _Found(add, extra, cannot, largest, skipped)


def _names(found: list[bytes]) -> str:
    shown = [name.decode("utf-8", "backslashreplace") for name in found[:_NAMED]]
    more = f" and {len(found) - _NAMED} more" if len(found) > _NAMED else ""
    return ", ".join(shown) + more


def _unreadable(worktree: str, ignored: list[bytes]) -> list[bytes]:
    plain = _listed(worktree, "ls-files", "-m", "-o", "--exclude-standard") or []
    root = Path(worktree)
    return [n for n in plain + ignored if not _readable(root / os.fsdecode(n))]


def unsaved_note(worktree: str) -> str:
    """Name the files that keep this tree from being archived."""
    found = _to_add(worktree)
    if found is None:
        return ""
    if locked := _unreadable(worktree, found.add + found.ignored):
        return f": cannot read {_names(locked)}"
    if found.cannot:
        return f": cannot archive ignored files {_names(found.cannot)}"
    if found.largest:
        return (
            f": ignored files are over the limit of {LIMIT} bytes or {FILES} files; "
            f"the largest are in {_names(found.largest)}"
        )
    return ""


def saved_list(worktree: str) -> str:
    """Name the never tracked files an archive holds, and folders it left out."""
    found = _to_add(worktree)
    if found is None:
        return ""
    lines = list[str]()
    if found.ignored:
        lines.append(f"Including ignored files: {_names(found.ignored)}")
    if found.skipped:
        lines.append(f"Skipped ignored folders: {', '.join(found.skipped)}")
    return ". ".join(lines)


def add_ignored(worktree: str, env: dict[str, str]) -> bool:
    """Add ignored files by name, which ``add -A`` skips when uncommitted.

    Names are bytes and go to git on stdin: they need not be UTF-8, and a long
    list does not fit on a command line. ``update-index`` takes each name
    literally and, unlike ``add``, stays fast with many of them. False when any
    cannot be added.
    """
    found = _to_add(worktree)
    if found is None or found.cannot or found.largest:
        return False
    names = found.add + found.ignored
    if not names:
        return True
    added = subprocess.run(
        ["git", "-C", worktree, "update-index", "--add", "-z", "--stdin"],
        input=b"\0".join(names) + b"\0",
        capture_output=True,
        check=False,
        env=env,
        timeout=120,
    )
    return added.returncode == 0
