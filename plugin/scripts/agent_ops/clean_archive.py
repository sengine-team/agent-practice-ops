"""Save dispatch work under ``refs/archive/`` before a stale worktree is removed."""

from __future__ import annotations

import os
import subprocess
import tempfile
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


def _snapshot(worktree: str, did: str) -> str | None:
    """Commit the worktree's tracked and untracked changes without touching it."""
    head = run_git(["rev-parse", "--verify", "HEAD"], worktree)
    if not head:
        return None
    with tempfile.TemporaryDirectory(prefix="agent-ops-archive-") as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        steps = (["read-tree", head], ["add", "-A", "--", "."])
        if any(run_git(step, worktree, env) is None for step in steps):
            return None
        tree = run_git(["write-tree"], worktree, env)
    if not tree:
        return None
    msg = f"agent-ops clean: uncommitted work of {did}"
    return run_git([*_IDENT, "commit-tree", tree, "-p", head, "-m", msg], worktree)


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
