"""Importing the hook entry loads only the guard modules, not the CLI graph."""

from __future__ import annotations

import json
import os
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
    assert len(loaded) <= 45, sorted(loaded)


_EVENT_PROBE = (
    "import io, json, sys; from agent_ops.hook import main; "
    "out, sys.stdout = sys.stdout, io.StringIO(); main([sys.argv[1]]); "
    "sys.stdout = out; "
    "print(json.dumps(sorted(m for m in sys.modules if m.startswith('agent_ops.'))))"
)
# Module ceilings for one event of a session with no run. Raise one only when
# the event's own path needs the new module.
_CEILINGS = {
    "PreToolUse": 56,
    "PostToolUse": 41,
    "UserPromptSubmit": 58,
    "Stop": 67,
    "SessionStart": 49,
}


@pytest.mark.parametrize(("event", "ceiling"), _CEILINGS.items())
def test_event_loads_only_what_it_needs(
    tmp_path: Path, event: str, ceiling: int
) -> None:
    payload: dict[str, object] = {"session_id": "s1", "cwd": str(tmp_path)}
    if event.endswith("ToolUse"):
        payload |= {"tool_name": "Bash", "tool_input": {"command": "ls"}}
    if event == "UserPromptSubmit":
        payload["prompt"] = "hi"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "AGENT_OPS_STATE_DIR": str(tmp_path / "state"),
        "AGENT_RUNS_HOOK_HOST": "claude",
        "AGENT_RUNS_NO_TICK": "1",
    }
    done = subprocess.run(
        [sys.executable, "-c", _EVENT_PROBE, event],
        cwd=SCRIPTS,
        env=env,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
    )
    names: list[str] = json.loads(done.stdout)
    assert "agent_ops.cli" not in names
    assert len(names) <= ceiling, names
    log = list((tmp_path / "state").rglob("*.jsonl"))
    assert not any("hook-error" in path.read_text() for path in log)
