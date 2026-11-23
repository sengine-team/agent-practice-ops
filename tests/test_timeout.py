"""The plugin's per-test timeout is armed and fires."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

CONFTEST = Path(__file__).with_name("conftest.py")


def test_timer_is_armed_with_the_default_limit() -> None:
    remaining, _interval = signal.getitimer(signal.ITIMER_REAL)
    assert 0 < remaining <= 60.0


@pytest.mark.timeout(5)
def test_marker_overrides_the_default_limit() -> None:
    remaining, _interval = signal.getitimer(signal.ITIMER_REAL)
    assert 0 < remaining <= 5.0


def test_forked_child_has_no_armed_timer() -> None:
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        remaining, _interval = signal.getitimer(signal.ITIMER_REAL)
        os.write(write_fd, b"0" if remaining == 0 else b"1")
        os._exit(0)
    os.close(write_fd)
    answer = os.read(read_fd, 1)
    os.close(read_fd)
    os.waitpid(pid, 0)
    assert answer == b"0"


def test_a_slow_test_fails_with_the_timeout_message(tmp_path: Path) -> None:
    (tmp_path / "conftest.py").write_text(CONFTEST.read_text())
    (tmp_path / "test_slow.py").write_text(
        "import time\n"
        "import pytest\n\n"
        "@pytest.mark.timeout(1)\n"
        "def test_sleeps() -> None:\n"
        "    time.sleep(30)\n"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            f"--basetemp={tmp_path / 'inner-base'}",
            "-W",
            "error",
            str(tmp_path / "test_slow.py"),
        ],
        cwd=tmp_path,
        env={k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "test exceeded 1 s timeout" in result.stdout
    assert "1 failed" in result.stdout
