"""Save dispatch work under ``refs/archive/`` before a stale worktree is removed."""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.dispatch_worktree import integration_branch

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree

_IDENT = ["-c", "user.name=agent-ops", "-c", "user.email=agent-ops@localhost"]


def run_git(args: list[str], cwd: str, env: dict[str, str] | None = None) -> str | None:
    res = subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=120,
    )
    return res.stdout.strip() if res.returncode == 0 else None


def patch_equivalent(git: Runner, rec: DispatchWorktree) -> bool:
    """True when every commit on the branch already landed, by patch ID."""
    try:
        target = f"refs/heads/{integration_branch(rec.repo, git)}"
    except ValueError:
        return False
    tip = f"refs/heads/{rec.branch}"
    if git(["-C", rec.repo, "show-ref", "--verify", "--quiet", tip]).returncode:
        return False
    res = git(["-C", rec.repo, "cherry", target, tip])
    lines = res.stdout.splitlines()
    return res.returncode == 0 and all(ln.startswith("-") for ln in lines)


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


def _add_forced(worktree: str, env: dict[str, str]) -> bool:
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


def _tree(worktree: str, head: str) -> str | None:
    """Write the tree of tracked and untracked files without touching the index."""
    with tempfile.TemporaryDirectory(prefix="agent-ops-archive-") as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        steps = (["read-tree", head], ["add", "-A", "--", "."])
        if any(run_git(step, worktree, env) is None for step in steps):
            return None
        if not _add_forced(worktree, env):
            return None
        return run_git(["write-tree"], worktree, env)


@dataclass(frozen=True)
class WorkState:
    """Everything a later removal would lose or orphan if it changed."""

    head_ref: str
    head: str
    tip: str
    tree: str
    status: str


def work_state(rec: DispatchWorktree) -> WorkState | None:
    """Read the worktree's commit, branch tip and files; None when unreadable."""
    if not Path(rec.worktree).is_dir():
        return None
    head = run_git(["rev-parse", "--verify", "HEAD"], rec.worktree)
    ref = run_git(["rev-parse", "--symbolic-full-name", "HEAD"], rec.worktree)
    tip = run_git(["rev-parse", "--verify", f"refs/heads/{rec.branch}"], rec.repo)
    status = run_git(["status", "--porcelain"], rec.worktree)
    tree = _tree(rec.worktree, head) if head else None
    if not (head and ref and tip and tree) or status is None:
        return None
    return WorkState(ref, head, tip, tree, status)


def _snapshot(worktree: str, did: str) -> str | None:
    """Commit the worktree's tracked and untracked changes without touching it."""
    head = run_git(["rev-parse", "--verify", "HEAD"], worktree)
    if not head:
        return None
    tree = _tree(worktree, head)
    if not tree:
        return None
    msg = f"agent-ops clean: uncommitted work of {did}"
    return run_git([*_IDENT, "commit-tree", tree, "-p", head, "-m", msg], worktree)


def holds(
    rec: DispatchWorktree, ref: str, state: WorkState | None, *, dirty: bool
) -> bool:
    """True when ``ref`` still holds what archiving ``state`` would save."""
    if not ref or state is None:
        return False
    want = state.tree
    if not dirty:  # the branch tip was saved, which a detached HEAD does not match
        want = run_git(["rev-parse", f"{state.tip}^{{tree}}"], rec.repo)
    args = ["rev-parse", "--verify", "--quiet", f"{ref}^{{tree}}"]
    held = run_git(args, rec.repo)
    return held is not None and held == want


def archive(rec: DispatchWorktree, *, dirty: bool, now: float) -> str:
    """Save the dirty snapshot or branch tip under ``refs/archive/``; empty on failure."""
    if dirty:
        commit = _snapshot(rec.worktree, rec.dispatch_id)
    else:
        commit = run_git(
            ["rev-parse", "--verify", f"refs/heads/{rec.branch}^{{commit}}"], rec.repo
        )
        if not commit and Path(rec.worktree).is_dir():
            commit = run_git(["rev-parse", "--verify", "HEAD"], rec.worktree)
    if not commit:
        return ""
    ref = f"refs/archive/dispatch/{rec.dispatch_id}/{int(now)}"
    return ref if run_git(["update-ref", ref, commit], rec.repo) is not None else ""
