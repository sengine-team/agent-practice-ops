"""Run an outside program from a list of arguments, as a value that tests can fake.

``spawn`` and the integrator call ``git`` and ``herdr`` through a
``Runner``: a function that takes the argument list (without the program's
name) and returns what the program did. ``make_runner`` builds the real one.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
import tomllib
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

NOT_FOUND = 127
LOST_OUTPUT = 125
"""The program ran, but its output could not be read."""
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
    stdout_bytes: bytes | None = None


class RawOutputArgs(tuple[str, ...]):
    """Request byte-preserving stdout for this invocation."""


type Runner = Callable[[Sequence[str]], CommandResult]


def _run_in_group(
    argv: Sequence[str],
    *,
    text: bool,
    timeout: float,
    cwd: Path | None,
    env: Mapping[str, str] | None,
) -> CommandResult:
    with subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=text,
        cwd=cwd,
        env=env,
        process_group=0,
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise
        except (OSError, UnicodeError) as exc:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            return CommandResult(LOST_OUTPUT, "", f"{argv[0]}: {exc}")
    if isinstance(stdout, bytes):
        return CommandResult(proc.returncode, "", os.fsdecode(stderr), stdout)
    return CommandResult(proc.returncode, stdout, stderr)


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
        run_env = {**os.environ, **env} if inherit_env and env is not None else env
        try:
            return _run_in_group(
                [program, *args],
                text=not isinstance(args, RawOutputArgs),
                timeout=timeout,
                cwd=cwd,
                env=run_env,
            )
        except FileNotFoundError:
            return CommandResult(NOT_FOUND, "", f"{program}: not found on PATH")
        except subprocess.TimeoutExpired:
            return CommandResult(TIMED_OUT, "", f"{program}: no answer in {timeout}s")
        except (OSError, UnicodeError) as exc:
            return CommandResult(NOT_FOUND, "", f"{program}: {exc}")

    return run


_MODEL_KIND_PREFIXES: tuple[tuple[str, str], ...] = (
    ("claude-", "claude"),
    ("opus", "claude"),
    ("sonnet", "claude"),
    ("haiku", "claude"),
    ("fable", "claude"),
    ("gpt-", "codex"),
    ("gemini-", "agy"),
    ("grok-", "grok"),
)
_MODEL_FLAGS = frozenset({"--model", "-m"})


def model_mismatch(kind: str, args: Sequence[str]) -> str:
    """Explain why ``args`` ask ``kind`` to run a model another host owns, or return ""."""
    model = ""
    for arg, nxt in zip(args, (*args[1:], ""), strict=False):
        flag, sep, value = arg.partition("=")
        if flag in _MODEL_FLAGS:
            model = value if sep else nxt
    low = model.lower()
    owner = next((k for p, k in _MODEL_KIND_PREFIXES if low.startswith(p)), kind)
    if owner == kind:
        return ""
    return f"model {model} is a {owner} model and cannot run on a {kind} host"


def owned_optional(kind: str, model: str | None) -> str | None:
    """Drop a model another host owns so the chosen kind keeps its own flags."""
    if model and model_mismatch(kind, ("--model", model)):
        return None
    return model


def owned_model(kind: str, model: str) -> str:
    """The requested model when ``kind`` owns it, otherwise empty."""
    return owned_optional(kind, model) or ""


def keep_handoff_note(path: Path) -> bool:
    """True when a handoff note already has text and must not be replaced."""
    return path.is_file() and bool(path.read_text(encoding="utf-8").strip())


def drop_unstarted_note(created: bool, result: str, path: Path) -> str:
    """Remove a checkpoint this attempt wrote when the replacement did not start."""
    started = result.startswith("rotated ") and not result.endswith("()")
    if created and not started:
        path.unlink(missing_ok=True)
    return result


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


def deadline_runner[**P](
    run: Callable[P, CommandResult],
    deadline: float,
    *,
    label: str,
    clock: Callable[[], float] = time.monotonic,
) -> Callable[P, CommandResult]:
    """Cap each call at the time left before ``deadline``; skip once it passes."""

    def bounded(*args: P.args, **kwargs: P.kwargs) -> CommandResult:
        left = deadline - clock()
        if left <= 0:
            return CommandResult(TIMED_OUT, "", f"skipped: {label} spent")
        tok = COMMAND_TIMEOUT.set(min(left, COMMAND_TIMEOUT.get()))
        try:
            return run(*args, **kwargs)
        finally:
            COMMAND_TIMEOUT.reset(tok)

    return bounded
