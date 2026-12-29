"""Save dispatch work under ``refs/archive/`` before a stale worktree is removed."""

from __future__ import annotations

import os
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_receipt
from agent_ops.clean_ignored import add_ignored, saved_list
from agent_ops.clean_ignored import unsaved_note as unsaved_note
from agent_ops.dispatch_worktree import integration_branch

if TYPE_CHECKING:
    from collections.abc import Generator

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


def _tree(worktree: str, head: str, extra: dict[str, str]) -> str | None:
    """Write the tree of tracked and untracked files without touching the index."""
    with tempfile.TemporaryDirectory(prefix="agent-ops-archive-") as tmp:
        env = {**os.environ, **extra, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        steps = (["read-tree", head], ["add", "-A", "--", "."])
        if any(run_git(step, worktree, env) is None for step in steps):
            return None
        if not add_ignored(worktree, env):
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


def work_state(
    rec: DispatchWorktree, extra: dict[str, str] | None = None
) -> WorkState | None:
    """Read the worktree's commit, branch tip and files; None when unreadable."""
    if not Path(rec.worktree).is_dir():
        return None
    head = run_git(["rev-parse", "--verify", "HEAD"], rec.worktree)
    ref = run_git(["rev-parse", "--symbolic-full-name", "HEAD"], rec.worktree)
    tip = run_git(["rev-parse", "--verify", f"refs/heads/{rec.branch}"], rec.repo)
    status = run_git(["status", "--porcelain"], rec.worktree)
    tree = _tree(rec.worktree, head, extra or {}) if head else None
    if not (head and ref and tip and tree) or status is None:
        return None
    return WorkState(ref, head, tip, tree, status)


@contextmanager
def scratch_objects(rec: DispatchWorktree) -> Generator[dict[str, str]]:
    """An environment that keeps new git objects out of the repository."""
    args = ["rev-parse", "--path-format=absolute", "--git-path", "objects"]
    real = run_git(args, rec.repo)
    with tempfile.TemporaryDirectory(prefix="agent-ops-preview-") as tmp:
        yield {
            "GIT_OBJECT_DIRECTORY": tmp,
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": real or "",
        }


def kept_for_folder(worktree: str) -> str:
    """Why the nested-repository walk kept a tree: it may only be unreadable."""
    errors = list[OSError]()
    _ = list(os.walk(worktree, onerror=errors.append))
    locked = sorted(
        os.path.relpath(str(error.filename), worktree)
        for error in errors
        if not isinstance(error, FileNotFoundError)
    )
    if locked:
        return f"it holds a folder that cannot be read: {', '.join(locked)}"
    return "it holds a nested repository or submodule"


def landed(
    git: Runner, rec: DispatchWorktree, state: WorkState | None
) -> tuple[bool, bool]:
    """Whether the tree holds unsaved work, and whether its branch already landed."""
    if beyond_head(rec, state):  # ignored files are not in status
        return True, False
    dirty = clean_receipt.worktree_is_dirty(git, rec.worktree)
    return dirty, not dirty and patch_equivalent(git, rec)


def _snapshot(worktree: str, did: str) -> str | None:
    """Commit the worktree's tracked and untracked changes without touching it."""
    head = run_git(["rev-parse", "--verify", "HEAD"], worktree)
    if not head:
        return None
    tree = _tree(worktree, head, {})
    if not tree:
        return None
    title = f"agent-ops clean: uncommitted work of {did}"
    args = [*_IDENT, "commit-tree", tree, "-p", head, "-m", title]
    if listed := saved_list(worktree):
        args += ["-m", listed]
    return run_git(args, worktree)


def saved_note(repo: str, ref: str) -> str:
    """The ignored files ``ref`` holds, as a sentence for a notice."""
    body = run_git(["log", "-1", "--format=%b", ref], repo) if ref else None
    return (
        f" {body}."
        if body and body.startswith(("Including ignored", "Skipped ignored"))
        else ""
    )


def beyond_head(rec: DispatchWorktree, state: WorkState | None) -> bool:
    """True when the tree holds more than the commit it is on, ignored files too."""
    if state is None:
        return False
    return run_git(["rev-parse", f"{state.head}^{{tree}}"], rec.repo) != state.tree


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
