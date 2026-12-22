"""Pytest plugin: dispatch admission sees ample RAM unless a test supplies its own.

The Windows job skips dispatch because its dependencies require fcntl.
"""

from __future__ import annotations

from importlib.util import find_spec
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _roomy_meminfo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if find_spec("fcntl") is None:
        return
    from agent_ops import dispatch_gate_checks

    meminfo = tmp_path / "meminfo"
    _ = meminfo.write_text("MemAvailable: 1073741824 kB\n", encoding="utf-8")
    monkeypatch.setattr(dispatch_gate_checks, "MEMINFO", meminfo)
