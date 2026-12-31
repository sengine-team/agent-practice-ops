"""Pytest plugin: dispatch admission sees ample RAM unless a test supplies its own.

The Windows job skips dispatch because its dependencies require fcntl.
"""

from __future__ import annotations

from importlib.util import find_spec
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(scope="session", autouse=True)
def _roomy_meminfo(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    if find_spec("fcntl") is None:
        yield
        return
    from agent_ops import dispatch_gate_checks

    meminfo = tmp_path_factory.mktemp("meminfo") / "meminfo"
    _ = meminfo.write_text("MemAvailable: 1073741824 kB\n", encoding="utf-8")
    original = dispatch_gate_checks.MEMINFO
    dispatch_gate_checks.MEMINFO = meminfo
    try:
        yield
    finally:
        dispatch_gate_checks.MEMINFO = original
