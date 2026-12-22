"""Git observation and one allowlisted process, with its output in a log."""

from __future__ import annotations

import errno
import os
import signal
import subprocess
from pathlib import Path

from agent_ops import host_os

_GIT_SECONDS = 30.0
_REAP_SECONDS = 5.0
_STATUS_FAILED = "git status failed\n"
_LIVE = "live"
_GONE = "gone"
_UNREAD = "unread"
_START_FIELD = 19


def write_observation(log_path: str, head: str, porcelain: str) -> None:
    """Record a checkout refusal. A command that runs keeps only its own output."""
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    shown = head.strip() or "unavailable"
    path.write_text(f"HEAD {shown}\n{porcelain}", encoding="utf-8")


class GitCheckout:
    """Read HEAD and porcelain, including untracked files, without changing the tree."""

    def observe(self, repo: str) -> tuple[str, str]:
        head = _output(("git", "rev-parse", "HEAD"), repo)
        status = _output(
            ("git", "status", "--porcelain=v1", "--untracked-files=all"), repo
        )
        shown = "" if head is None else head.strip()
        if status is None:
            return shown, _STATUS_FAILED
        return shown, status


class SubprocessRun:
    """Run one argv in the checkout and return its exit code, or None on timeout."""

    def run(
        self,
        argv: tuple[str, ...],
        *,
        cwd: str,
        timeout_s: float,
        log_path: str,
    ) -> int | None:
        path = Path(log_path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            return _spawn(argv, cwd, timeout_s, path)
        except OSError as exc:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{exc}\n", encoding="utf-8")
            return 127


def _output(argv: tuple[str, ...], cwd: str) -> str | None:
    try:
        done = subprocess.run(
            argv,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_GIT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return done.stdout


def stop_recorded(log_path: str) -> None:
    """Kill the saved process group when its start time still matches."""
    recorded = _read_pid(Path(f"{log_path}.pid"))
    if recorded is None:
        return
    pid, started = recorded
    state, current = _proc_start(pid)
    if state == _LIVE and current == started:
        _kill_group(pid)
        return
    if state in {_GONE, _LIVE}:
        _clear_pid(Path(log_path))


def _spawn(argv: tuple[str, ...], cwd: str, timeout_s: float, path: Path) -> int | None:
    with path.open("wb") as log:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            _record_pid(path, proc.pid)
            return _wait(proc, timeout_s)
        finally:
            if proc.poll() is None:
                _reap(proc)
            if proc.poll() is not None:
                _clear_pid(path)


def _record_pid(log: Path, pid: int) -> None:
    state, started = _proc_start(pid)
    if state != _LIVE:
        return
    Path(f"{log}.pid").write_text(f"{pid} {started}\n", encoding="utf-8")


def _read_pid(path: Path) -> tuple[int, str] | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    pid_text, _gap, started = text.partition(" ")
    if not pid_text.isdecimal() or not started.isdecimal():
        return None
    return int(pid_text), started


def _darwin_start(pid: int) -> tuple[str, str]:
    try:
        return _LIVE, str(host_os.process_facts(pid).start)
    except OSError as exc:
        return (_GONE if exc.errno == errno.ESRCH else _UNREAD), ""


def _proc_start(pid: int) -> tuple[str, str]:
    """Return the live start time. In /proc, field 22 is the 20th value after comm."""
    if host_os.DARWIN:
        return _darwin_start(pid)
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return _GONE, ""
        return _UNREAD, ""
    end = stat.rfind(")")
    fields: list[str] = stat[end + 1 :].split() if end >= 0 else []
    if len(fields) <= _START_FIELD or not fields[_START_FIELD].isdecimal():
        return _UNREAD, ""
    return _LIVE, fields[_START_FIELD]


def _clear_pid(log: Path) -> None:
    try:
        Path(f"{log}.pid").unlink()
    except OSError:
        return


def _wait(proc: subprocess.Popen[bytes], timeout_s: float) -> int | None:
    try:
        return proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return None


def _reap(proc: subprocess.Popen[bytes]) -> None:
    _stop(proc)
    if _joined(proc):
        return
    try:
        proc.kill()
    except OSError:
        return
    _ = _joined(proc)


def _joined(proc: subprocess.Popen[bytes]) -> bool:
    try:
        _ = proc.wait(timeout=_REAP_SECONDS)
    except subprocess.TimeoutExpired:
        return False
    return True


def _stop(proc: subprocess.Popen[bytes]) -> None:
    _kill_group(proc.pid)
    if proc.poll() is not None:
        return
    try:
        proc.kill()
    except OSError:
        return


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        return
