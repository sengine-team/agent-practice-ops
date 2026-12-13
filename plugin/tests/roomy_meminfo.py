"""Pytest plugin: dispatch admission sees ample RAM unless a test supplies its own.

On Windows, which has no fcntl, it does nothing: dispatch_gate imports fcntl
through runs.py, and the Windows CI job runs only modules that never touch it.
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
    from agent_ops import dispatch_gate

    meminfo = tmp_path / "meminfo"
    _ = meminfo.write_text("MemAvailable: 1073741824 kB\n", encoding="utf-8")
    monkeypatch.setattr(dispatch_gate, "MEMINFO", meminfo)
