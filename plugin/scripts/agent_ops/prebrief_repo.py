"""Git paths and command execution for the pre-brief audit."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

GIT_SECONDS = 5.0
_BASE_REFS = ("origin/HEAD", "master", "main")
_WORKTREE_DIFFS = (
    ("diff", "-z", "--name-only", "--diff-filter=ACMR", "HEAD"),
    ("diff", "-z", "--name-only", "--cached", "--diff-filter=ACMR"),
    ("ls-files", "-z", "--others", "--exclude-standard"),
)


@dataclass(frozen=True)
class CommandResult:
    """Stdout and status from one finished command."""

    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False


class CommandRunner(Protocol):
    """Runs one argv list and returns its output."""

    def __call__(
        self, argv: Sequence[str], *, cwd: Path, timeout: float
    ) -> CommandResult:
        """Run ``argv`` in ``cwd`` and stop after ``timeout`` seconds."""
        ...


def default_run(argv: Sequence[str], *, cwd: Path, timeout: float) -> CommandResult:
    """Run ``argv`` with the real process environment."""
    import subprocess

    try:
        done = subprocess.run(
            list(argv),
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return CommandResult(124, "", "timed out", timed_out=True)
    except (OSError, UnicodeError) as exc:
        return CommandResult(127, "", str(exc))
    return CommandResult(done.returncode, done.stdout, done.stderr)


def git_result(root: Path, args: Sequence[str], run: CommandRunner) -> CommandResult:
    return run(("git", "-C", str(root), *args), cwd=root, timeout=GIT_SECONDS)


def git_stdout(root: Path, args: Sequence[str], run: CommandRunner) -> str | None:
    result = git_result(root, args, run)
    if result.timed_out or result.returncode != 0:
        return None
    return result.stdout


def filesystem_root(cwd: str) -> Path | None:
    """The nearest parent whose ``.git`` entry is a file or a directory."""
    start = Path(cwd)
    for parent in (start, *start.parents):
        git_entry = parent / ".git"
        if git_entry.is_dir() or git_entry.is_file():
            return parent
    return None


def git_root(cwd: str, run: CommandRunner) -> Path | None:
    """The worktree that contains ``cwd``, or None when it is not a repository."""
    top = git_stdout(Path(cwd), ("rev-parse", "--show-toplevel"), run)
    return Path(top.rstrip("\n")) if top else None


def main_checkout(root: Path, run: CommandRunner) -> Path | None:
    """The main checkout that owns this worktree."""
    text = git_stdout(root, ("rev-parse", "--git-common-dir"), run)
    if not text:
        return None
    common = (root / text.rstrip("\n")).resolve()
    return common.parent if common.name == ".git" else None


def _names(root: Path, args: Sequence[str], run: CommandRunner) -> list[str] | None:
    text = git_stdout(root, args, run)
    if text is None:
        return None
    return [part for part in text.split("\0") if part]


def base_ref(root: Path, run: CommandRunner) -> str | None:
    for ref in _BASE_REFS:
        if git_stdout(root, ("rev-parse", "--verify", "--quiet", ref), run) is not None:
            return ref
    return None


def merge_base(root: Path, run: CommandRunner, sha: str) -> str | None:
    ref = base_ref(root, run)
    if ref is None:
        return None
    output = git_stdout(root, ("merge-base", ref, sha), run)
    return (output or "").strip() or None


def changed_files(root: Path, run: CommandRunner) -> tuple[str, ...] | None:
    """Repo-relative files changed on the branch or in the worktree.

    None when git cannot list the worktree diff.
    """
    names: list[str] = []
    base = base_ref(root, run)
    commands = list(_WORKTREE_DIFFS)
    if base is not None:
        commands.append(
            ("diff", "-z", "--name-only", "--diff-filter=ACMR", f"{base}...HEAD")
        )
    for args in commands:
        listed = _names(root, args, run)
        if listed is None:
            return None
        names.extend(listed)
    existing = {name for name in names if (root / name).is_file()}
    return tuple(sorted(existing))


def marker_tracked(root: Path, relative: str, run: CommandRunner) -> bool:
    """Whether git already tracks ``relative``."""
    result = git_result(root, ("ls-files", "--error-unmatch", "--", relative), run)
    return result.returncode == 0 and not result.timed_out


def deadline_runner(run: CommandRunner, deadline: float) -> CommandRunner:
    """Stop starting commands once ``deadline`` has passed."""

    def limited(argv: Sequence[str], *, cwd: Path, timeout: float) -> CommandResult:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return CommandResult(124, "", "timed out", timed_out=True)
        return run(argv, cwd=cwd, timeout=min(timeout, remaining))

    return limited
