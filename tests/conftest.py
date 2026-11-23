"""Make the plugin's scripts folder importable, and time out any test that hangs."""

from __future__ import annotations

import os
import signal
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import FrameType

SCRIPTS = str(Path(__file__).parents[1] / "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

DEFAULT_TIMEOUT_SECONDS = 60.0


def _disarm_timer() -> None:
    signal.setitimer(signal.ITIMER_REAL, 0)


# A forked child must never carry the parent's armed timer.
os.register_at_fork(after_in_child=_disarm_timer)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "timeout(seconds): fail the test if it runs longer than this many seconds "
        f"(default {DEFAULT_TIMEOUT_SECONDS:g})",
    )


def _limit_for(request: pytest.FixtureRequest) -> float:
    marker = request.node.get_closest_marker("timeout")
    if marker is None or not marker.args:
        return DEFAULT_TIMEOUT_SECONDS
    seconds = marker.args[0]
    if not isinstance(seconds, int | float) or seconds <= 0:
        message = f"timeout marker needs a positive number of seconds, got {seconds!r}"
        raise pytest.UsageError(message)
    return float(seconds)


@pytest.fixture(autouse=True)
def _test_timeout(request: pytest.FixtureRequest) -> Iterator[None]:
    """Arm a per-test wall-clock timer in the main thread of the pytest process."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    limit = _limit_for(request)

    def on_timeout(_signum: int, _frame: FrameType | None) -> None:
        pytest.fail(f"test exceeded {limit:g} s timeout", pytrace=False)

    previous = signal.signal(signal.SIGALRM, on_timeout)
    signal.setitimer(signal.ITIMER_REAL, limit)
    try:
        yield
    finally:
        _disarm_timer()
        signal.signal(signal.SIGALRM, previous)
