"""Scratch checkout, scratch HOME, time limits and command running for checks."""

from __future__ import annotations

import errno
import os
import re
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Generator

type Outcome = Literal["pass", "fail", "not-run"]
_OUTPUT_LIMIT = 2000
_TIMED_OUT = "timed out after"
_NO_TIME = "total time limit reached"
_DROPPED_ENV = ("AGENT_OPS_", "AGENT_RUNS_", "HERDR_")
_STORAGE_ERRNOS = frozenset({errno.ENOSPC, errno.EDQUOT})
_STORAGE_DIAGNOSTIC = re.compile(
    r"^(?:E[ \t]+)?(?:OSError: )?"
    rf"(?:\[Errno {errno.ENOSPC}\] No space left on device|"
    rf"\[Errno {errno.EDQUOT}\] Disk quota exceeded)(?::|$)",
    re.MULTILINE,
)


class ScratchStorageError(ValueError):
    """Scratch setup exhausted space or quota before the suite could run."""


def storage_diagnostic(output: str) -> bool:
    return _STORAGE_DIAGNOSTIC.search(output) is not None


@dataclass(frozen=True)
class Limits:
    check_seconds: float = 300.0
    total_seconds: float = 1800.0


@dataclass(frozen=True)
class CheckResult:
    kind: str
    target: str
    outcome: Outcome
    exit: int | None = None
    output: str = ""
    seconds: float = 0.0
    incomplete: bool = False  # Stopped by a time limit: neither pass nor fail.


@dataclass(frozen=True)
class Scratch:
    root: Path
    checkout: Path
    home: Path
    disk_fallback: bool = False

    @property
    def temp(self) -> Path:
        """Return this run's own TMPDIR: pytest runs that share one delete each other's folders."""
        return self.root / "t"

    def env(self) -> dict[str, str]:
        base = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(_DROPPED_ENV)
        }
        home = Path.home()
        config_home = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
        data_home = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
        cache = os.environ.get("UV_CACHE_DIR") or str(home / ".cache" / "uv")
        mise_config = os.environ.get("MISE_CONFIG_DIR") or str(config_home / "mise")
        mise_data = os.environ.get("MISE_DATA_DIR") or str(data_home / "mise")
        if self.disk_fallback:
            base["BUILD_SCRATCH_ROOT"] = str(self.temp)
        return {
            **base,
            "HOME": str(self.home),
            "TMPDIR": str(self.temp),
            "XDG_STATE_HOME": str(self.home / ".local" / "state"),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "UV_CACHE_DIR": cache,
            "MISE_CONFIG_DIR": mise_config,
            "MISE_DATA_DIR": mise_data,
            "PYTHONDONTWRITEBYTECODE": "1",
        }


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )


def _disk_backed(path: Path) -> bool:
    try:
        mount = subprocess.run(
            [
                "findmnt",
                "--noheadings",
                "--evaluate",
                "--output",
                "SOURCE,FSTYPE",
                "--target",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    block_mount = r"/dev/(?!z?ram)\S+\s+(?:btrfs|ext[234]|f2fs|xfs)"
    return (
        mount.returncode == 0
        and re.fullmatch(block_mount, mount.stdout.strip()) is not None
    )


def log_has_storage_failure(log: Path) -> bool:
    try:
        with log.open(encoding="utf-8", errors="replace") as stream:
            return any(storage_diagnostic(line.rstrip("\r\n")) for line in stream)
    except FileNotFoundError:
        return False


def disk_scratch_root() -> Path | None:
    """Choose an existing local disk filesystem and test a real write there."""
    for raw in (
        os.environ.get("BUILD_SCRATCH_ROOT", ""),
        "/var/tmp",
    ):
        path = Path(raw)
        if not path.is_absolute():
            continue
        try:
            path = path.resolve(strict=True)
            if not path.is_dir() or not _disk_backed(path):
                continue
            space = path.stat()  # Confirm the resolved directory still exists.
            capacity = os.statvfs(path)
            if not capacity.f_bavail or (capacity.f_files and not capacity.f_favail):
                continue
            with tempfile.NamedTemporaryFile(dir=path) as probe:
                _ = probe.write(b"agent-ops scratch probe\n")
                probe.flush()
                os.fsync(probe.fileno())
            if path.stat().st_dev == space.st_dev:
                return path
        except OSError:
            continue
    return None


def _prepare(scratch: Scratch, repo: Path, sha: str) -> None:
    for sub in (".local/state", ".config", ".cache"):
        (scratch.home / sub).mkdir(parents=True)
    scratch.temp.mkdir()
    added = _git(repo, "worktree", "add", "--detach", str(scratch.checkout), sha)
    if added.returncode != 0:
        detail = f"cannot check out {sha}: {added.stderr.strip()}"
        if re.search(
            r"^(?:fatal|error): .*\b(?:No space left on device|Disk quota exceeded)$",
            added.stderr,
            re.MULTILINE,
        ):
            raise ScratchStorageError(detail)
        raise ValueError(detail)


@contextmanager
def scratch_checkout(
    repo: Path, sha: str, *, parent: Path | None = None
) -> Generator[Scratch]:
    """Make a detached worktree and empty HOME under TMPDIR, removed afterwards."""
    try:
        root = Path(tempfile.mkdtemp(prefix="agent-ops-verify-", dir=parent))
    except OSError as exc:
        if exc.errno in _STORAGE_ERRNOS:
            raise ScratchStorageError(str(exc)) from exc
        raise
    scratch = Scratch(root, root / "checkout", root / "home", parent is not None)
    try:
        try:
            _prepare(scratch, repo, sha)
        except OSError as exc:
            if exc.errno in _STORAGE_ERRNOS:
                raise ScratchStorageError(str(exc)) from exc
            raise
        yield scratch
    finally:
        _ = _git(repo, "worktree", "remove", "--force", str(scratch.checkout))
        _ = _git(repo, "worktree", "prune")
        shutil.rmtree(root, ignore_errors=True)


def clip(text: str) -> str:
    return text.encode()[:_OUTPUT_LIMIT].decode(errors="ignore")


class Clock:
    def __init__(self, limits: Limits) -> None:
        self.limits: Limits = limits
        self.deadline: float = time.monotonic() + limits.total_seconds

    def budget(self) -> float:
        return min(self.limits.check_seconds, self.deadline - time.monotonic())


def stopped_by_limit(code: int | None, output: str) -> bool:
    return code is None and (output == _NO_TIME or output.startswith(_TIMED_OUT))


def command(
    argv: list[str], scratch: Scratch, timeout: float
) -> tuple[int | None, str, float]:
    started = time.monotonic()
    if timeout <= 0:
        return None, _NO_TIME, 0.0
    try:
        done = subprocess.run(
            argv,
            cwd=scratch.checkout,
            env=scratch.env(),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"{_TIMED_OUT} {timeout:.0f}s", time.monotonic() - started
    except OSError as exc:
        return None, str(exc), time.monotonic() - started
    return done.returncode, done.stdout + done.stderr, time.monotonic() - started
