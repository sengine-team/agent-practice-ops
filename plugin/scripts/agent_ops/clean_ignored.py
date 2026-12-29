"""The ignored files a worktree holds that its archive must add by name."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def _forced(worktree: str) -> tuple[list[bytes], list[bytes]] | None:
    """Ignored files the index names: those to add, and those that cannot be.

    A file behind a symlinked folder that leads out of the tree survives the
    removal, so it is in neither list. None when git cannot list them.
    """
    listed = subprocess.run(
        ["git", "-C", worktree, "ls-files", "-z", "-c", "-i", "--exclude-standard"],
        capture_output=True,
        check=False,
        timeout=120,
    )
    if listed.returncode != 0:
        return None
    root = Path(worktree)
    add, cannot = list[bytes](), list[bytes]()
    for name in filter(None, listed.stdout.split(b"\0")):
        path = root / os.fsdecode(name)
        parents = Path(os.fsdecode(name)).parents[:-1]
        if not os.path.lexists(path):
            cannot.append(name)
        elif any((root / parent).is_symlink() for parent in parents):
            if path.parent.resolve().is_relative_to(root.resolve()):
                cannot.append(name)
        elif path.is_dir() and not path.is_symlink():
            cannot.append(name)
        else:
            add.append(name)
    return add, cannot


def unsaved_note(worktree: str) -> str:
    """Name the force-added paths that keep this tree from being archived."""
    found = _forced(worktree)
    if found is None or not found[1]:
        return ""
    names = ", ".join(name.decode("utf-8", "backslashreplace") for name in found[1])
    return f": cannot archive force-added {names}"


def add_forced(worktree: str, env: dict[str, str]) -> bool:
    """Add ignored files the index names, which ``add -A`` skips when uncommitted.

    Names are bytes and go to git on stdin: they need not be UTF-8, and a long
    list does not fit on a command line. False when any cannot be added.
    """
    found = _forced(worktree)
    if found is None or found[1]:
        return False
    if not found[0]:
        return True
    source = ["--pathspec-from-file=-", "--pathspec-file-nul"]
    added = subprocess.run(
        ["git", "-C", worktree, "--literal-pathspecs", "add", "-f", *source],
        input=b"\0".join(found[0]),
        capture_output=True,
        check=False,
        env=env,
        timeout=120,
    )
    return added.returncode == 0
