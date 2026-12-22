"""Importing the hook entry loads only the guard modules, not the CLI graph."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[1] / "scripts"
_PROBE = (
    "import json, sys; import agent_ops.hook; "
    "print(json.dumps(sorted(m for m in sys.modules if m.startswith('agent_ops'))))"
)
# Each was loaded at import time before the hook import was made lazy.
_HEAVY = (
    "agent_ops.cli",
    "agent_ops.token_usage",
    "agent_ops.token_usage_store",
    "agent_ops.dispatch_cli",
    "agent_ops.dispatch_gate",
    "agent_ops.desk_ready",
    "agent_ops.desk_wake",
    "agent_ops.oversee",
    "agent_ops.collide",
    "agent_ops.rotation_stop",
    "agent_ops.decision_records",
    "agent_ops.merge_holds",
    "agent_ops.fleet",
    "agent_ops.wake",
    "agent_ops.message",
)


@pytest.fixture(scope="module")
def loaded() -> set[str]:
    done = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=SCRIPTS,
        capture_output=True,
        text=True,
        check=True,
    )
    names: list[str] = json.loads(done.stdout)
    return set(names)


@pytest.mark.parametrize("module", _HEAVY)
def test_hook_import_skips_heavy_module(loaded: set[str], module: str) -> None:
    assert module not in loaded


def test_hook_import_stays_small(loaded: set[str]) -> None:
    assert len(loaded) <= 110, sorted(loaded)
