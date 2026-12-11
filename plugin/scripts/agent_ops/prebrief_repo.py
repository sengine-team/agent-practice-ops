"""Git paths and command execution for the pre-brief audit."""

from __future__ import annotations

import hashlib
import math
import subprocess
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
_FINGERPRINT_COMMANDS = (
    ("rev-parse", "HEAD"),
    ("diff", "HEAD"),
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


def _git(root: Path, args: Sequence[str], run: CommandRunner) -> CommandResult:
    return run(("git", "-C", str(root), *args), cwd=root, timeout=GIT_SECONDS)


def _stdout(root: Path, args: Sequence[str], run: CommandRunner) -> str | None:
    result = _git(root, args, run)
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
    start = Path(cwd)
    result = run(
        ("git", "-C", str(start), "rev-parse", "--show-toplevel"),
        cwd=start,
        timeout=GIT_SECONDS,
    )
    if result.timed_out or result.returncode != 0:
        return None
    text = result.stdout.strip()
    return Path(text) if text else None


def main_checkout(root: Path, run: CommandRunner) -> Path | None:
    """The main checkout that owns this worktree."""
    text = _stdout(
        root, ("rev-parse", "--path-format=absolute", "--git-common-dir"), run
    )
    if text is None:
        text = _stdout(root, ("rev-parse", "--git-common-dir"), run)
        if text is None:
            return None
        common = Path(text.strip())
        if not common.is_absolute():
            common = (root / common).resolve()
    else:
        common = Path(text.strip())
    if common.name != ".git":
        return None
    return common.parent


def _names(root: Path, args: Sequence[str], run: CommandRunner) -> list[str] | None:
    text = _stdout(root, args, run)
    if text is None:
        return None
    return [part for part in text.split("\0") if part]


def _base_ref(root: Path, run: CommandRunner) -> str | None:
    for ref in _BASE_REFS:
        if _stdout(root, ("rev-parse", "--verify", "--quiet", ref), run) is not None:
            return ref
    return None


def changed_files(root: Path, run: CommandRunner) -> tuple[str, ...] | None:
    """Repo-relative files changed on the branch or in the worktree.

    None when git cannot list the worktree diff.
    """
    names: list[str] = []
    base = _base_ref(root, run)
    if base is not None:
        listed = _names(
            root,
            ("diff", "-z", "--name-only", "--diff-filter=ACMR", f"{base}...HEAD"),
            run,
        )
        if listed is not None:
            names.extend(listed)
    for args in _WORKTREE_DIFFS:
        listed = _names(root, args, run)
        if listed is None:
            return None
        names.extend(listed)
    existing = {name for name in names if (root / name).is_file()}
    return tuple(sorted(existing))


def tree_fingerprint(
    root: Path, run: CommandRunner, deadline: float = math.inf
) -> str | None:
    """A hash of HEAD, the tracked diff, and untracked file contents."""
    chunks: list[bytes] = []
    for args in _FINGERPRINT_COMMANDS:
        text = _stdout(root, args, run)
        if text is None:
            return None
        chunks.append(text.encode())
    others = _stdout(root, ("ls-files", "-z", "--others", "--exclude-standard"), run)
    if others is None:
        return None
    for name in sorted(part for part in others.split("\0") if part):
        if time.monotonic() > deadline:
            return None
        try:
            data = (root / name).read_bytes()
        except OSError:
            return None
        chunks.append(name.encode())
        chunks.append(hashlib.sha256(data).digest())
    return hashlib.sha256(b"\0".join(chunks)).hexdigest()


def find_test_audit(root: Path, run: CommandRunner) -> Path | None:
    """``scripts/test_audit.py`` in this repo, or in the sibling builds checkout."""
    local = root / "scripts" / "test_audit.py"
    if local.is_file():
        return local
    main = main_checkout(root, run)
    if main is None:
        return None
    sibling = main.parent / "agent-practice-builds" / "scripts" / "test_audit.py"
    if sibling.is_file():
        return sibling
    return None


def marker_tracked(root: Path, relative: str, run: CommandRunner) -> bool:
    """Whether git already tracks ``relative``."""
    result = _git(root, ("ls-files", "--error-unmatch", "--", relative), run)
    return result.returncode == 0 and not result.timed_out
