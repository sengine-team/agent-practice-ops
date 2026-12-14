"""Run an outside program from a list of arguments, as a value that tests can fake.

``spawn`` and the integrator call ``git`` and ``herdr`` through a
``Runner``: a function that takes the argument list (without the program's
name) and returns what the program did. ``make_runner`` builds the real one.
"""

from __future__ import annotations

import os
import subprocess
import tomllib
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.git_merge_diagnostics import MergeFailure as MergeFailure
from agent_ops.git_merge_diagnostics import failed_hooks
from agent_ops.git_merge_diagnostics import merge_failure as merge_failure

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

NOT_FOUND = 127
TIMED_OUT = 124
COMMAND_TIMEOUT = ContextVar("command_timeout", default=float("inf"))
COMMAND_SECONDS = 120.0  # `herdr agent start` waits up to 30 s for the agent
PEER_SSH = "peer-ssh"
"""Rides this machine's existing SSH master to a peer; it never logs in."""


@dataclass(frozen=True)
class CommandResult:
    """What a finished program left behind."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


type Runner = Callable[[Sequence[str]], CommandResult]


def make_runner(
    program: str,
    *,
    seconds: float = COMMAND_SECONDS,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    inherit_env: bool = True,
) -> Runner:
    """A ``Runner`` for ``program``, found on ``PATH`` at each call."""

    def run(args: Sequence[str]) -> CommandResult:
        timeout = min(seconds, COMMAND_TIMEOUT.get())
        try:
            done = subprocess.run(
                [program, *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                cwd=cwd,
                env={**os.environ, **env} if inherit_env and env is not None else env,
            )
        except FileNotFoundError:
            return CommandResult(NOT_FOUND, "", f"{program}: not found on PATH")
        except subprocess.TimeoutExpired:
            return CommandResult(TIMED_OUT, "", f"{program}: no answer in {timeout}s")
        except (OSError, UnicodeError) as exc:
            return CommandResult(NOT_FOUND, "", f"{program}: {exc}")
        return CommandResult(done.returncode, done.stdout, done.stderr)

    return run


def merge_commit(
    repo: str, *args: str, git: Runner | None = None
) -> tuple[CommandResult, tuple[str, ...]]:
    argv = ["-C", repo, "merge", "--no-ff", "--no-edit", *args]
    if git is not None:
        return git(argv), ()
    with TemporaryDirectory(prefix="agent-ops-merge-") as folder:
        trace = Path(folder) / "trace.jsonl"
        result = make_runner("git", env={"GIT_TRACE2_EVENT": str(trace)})(argv)
        if result.returncode == 0 or not trace.is_file():
            return result, ()
        with trace.open(encoding="utf-8", errors="replace") as events:
            return result, failed_hooks(events)


VERIFICATION_RECEIPT = "verification-receipt"


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def receipts_enforced(config: Path) -> bool:
    """Only the explicit enforce mode blocks on receipt failures."""
    try:
        settings: dict[str, object] = tomllib.loads(config.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return False
    receipts = settings.get("receipts")
    return _is_table(receipts) and receipts.get("mode") == "enforce"


def verify_receipt(root: Path, sha: str, base: str) -> str:
    """Verify the pinned tip and base, returning the diagnostic on failure."""
    result = make_runner(VERIFICATION_RECEIPT, cwd=root)(
        ("verify", "--repo", str(root.absolute()), "--sha", sha, "--base", base)
    )
    if result.returncode == 0:
        return ""
    output = "\n".join(
        part.strip() for part in (result.stdout, result.stderr) if part.strip()
    )
    return output or f"{VERIFICATION_RECEIPT} exited {result.returncode}"


def git_common_dir(repo: Path, git: Runner) -> Path | None:
    """Look up the absolute Git directory shared by the repository's worktrees."""
    result = git(
        ["-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"]
    )
    path = result.stdout.strip()
    return Path(path) if result.returncode == 0 and path else None
