"""Pytest plugin: POSIX without /proc (macOS) makes cleanup call all worktrees busy; scan none."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _empty_cwd_scan_without_proc(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "posix" and not Path("/proc").is_dir():
        monkeypatch.setattr("agent_ops.cleanup_git.proc_cwds", tuple)
