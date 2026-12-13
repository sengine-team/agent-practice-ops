"""Pytest plugin: dispatch admission sees ample RAM unless a test supplies its own."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _roomy_meminfo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_ops import dispatch_gate

    meminfo = tmp_path / "meminfo"
    _ = meminfo.write_text("MemAvailable: 1073741824 kB\n", encoding="utf-8")
    monkeypatch.setattr(dispatch_gate, "MEMINFO", meminfo)
