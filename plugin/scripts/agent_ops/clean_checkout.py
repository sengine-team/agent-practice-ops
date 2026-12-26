"""Verify branch ancestry and dirty checkout evidence before pane closure."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import dirty_report
from agent_ops.dispatch_worktree import integration_branch

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree


def _merged(git: Runner, rec: DispatchWorktree, *, missing: bool = False) -> bool:
    """A stale record can name a moved branch or a detached worktree."""
    try:
        target = f"refs/heads/{integration_branch(rec.repo, git)}"
    except ValueError:
        return False
    repo = ["-C", rec.repo]
    branch = f"refs/heads/{rec.branch}"
    if target == branch:
        return False
    present = git([*repo, "show-ref", "--verify", "--quiet", branch])
    if present.returncode not in (0, 1):
        return False
    ancestor = [*repo, "merge-base", "--is-ancestor"]
    if not present.returncode and git([*ancestor, branch, target]).returncode:
        return False
    if missing:
        return True
    head = git(["-C", rec.worktree, "rev-parse", "--verify", "HEAD"])
    revision = head.stdout.strip()
    return (
        not head.returncode
        and bool(revision)
        and not git([*ancestor, revision, target]).returncode
    )


def worktree_reason(git: Runner, rec: DispatchWorktree) -> str:
    try:
        _ = Path(rec.worktree).stat()
    except FileNotFoundError:
        missing = True
    except OSError:
        return "cannot verify dispatch worktree"
    else:
        missing = False
        status = git(
            ["-C", rec.worktree, "status", "--porcelain", "--untracked-files=normal"]
        )
        if status.returncode:
            return "cannot verify dispatch worktree"
        if dirty_report.no_pycache(status.stdout).strip():
            return "uncommitted worktree changes"
    if rec.status == "merged" and not _merged(git, rec, missing=missing):
        return "dispatch merge not verified"
    return ""


def dirty_checkout(git: Runner, cwd: str) -> bool:
    root = Path(cwd)
    if not root.is_dir():
        return False
    for parent in (root, *root.parents):
        marker = parent / ".git"
        if marker.is_file() or (marker / "HEAD").exists():
            return dirty_report.probe_dirty(git, cwd) is not None
        if parent.is_mount():
            break
    return False


def _primary_identity(git: Runner, path: Path) -> tuple[str, str] | None:
    result = git(
        [
            "--no-optional-locks",
            "-C",
            str(path),
            "rev-parse",
            "--path-format=absolute",
            "--show-toplevel",
            "--absolute-git-dir",
            "--git-common-dir",
        ]
    )
    lines = result.stdout.splitlines()
    if result.returncode or len(lines) != 3:
        return None
    top, git_dir, common_dir = lines
    root = Path(top)
    inside = root.is_absolute() and path.is_relative_to(root)
    primary = Path(git_dir).is_absolute() and git_dir == common_dir
    return (top, git_dir) if inside and primary else None


def primary_checkout(git: Runner, repo: str, cwds: tuple[str, ...]) -> bool:
    """Verify every pane path belongs to the launch repo's primary checkout."""
    paths = tuple(Path(cwd) for cwd in (repo, *cwds))
    if not cwds or not all(path.is_absolute() for path in paths):
        return False
    try:
        launch, *locations = (path.resolve(strict=True) for path in paths)
    except (OSError, RuntimeError, ValueError):
        return False
    expected = _primary_identity(git, launch)
    if expected is None or any(
        _primary_identity(git, path) != expected for path in set(locations) - {launch}
    ):
        return False
    status = git(
        [
            "--no-optional-locks",
            "-C",
            expected[0],
            "status",
            "--porcelain",
            "--untracked-files=normal",
        ]
    )
    return status.returncode == 0
