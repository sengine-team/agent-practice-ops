"""The shipped hook files register the right events, each the same thin way."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import cast

import pytest

ROOT = Path(__file__).parents[1]
CLAUDE = ROOT / "hooks" / "hooks.json"
CODEX = ROOT / "hooks" / "codex" / "hooks.json"
CODEX_BLOCK = ROOT / "hooks" / "codex" / "managed_block.toml"
GROK = ROOT / "hooks" / "grok" / "agent-ops-gate.json"
AGY = ROOT / "hooks.json"  # agy reads hooks only from the plugin root
AGY_QUESTION = ROOT / "tests" / "fixtures" / "agy-1.6.2-pre-ask-question.json"
ENTRY = "hooks/common/hook.py"

TOOL_EVENTS = {"PreToolUse", "PostToolUse", "PostToolUseFailure"}
EXPECTED: dict[str, set[str]] = {
    "claude": {
        "SessionStart",
        "UserPromptSubmit",
        "Stop",
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
    },
    "codex": {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"},
    "grok": {
        "SessionStart",
        "UserPromptSubmit",
        "Stop",
        "PreToolUse",
        "PostToolUse",
        "SubagentStart",
    },
}
FILES = {"claude": CLAUDE, "codex": CODEX, "grok": GROK}
TIMEOUTS = {
    "PreToolUse": 5,
    "PostToolUse": 5,
    "PostToolUseFailure": 5,
    "SubagentStart": 5,
    "UserPromptSubmit": 10,
    "Stop": 10,
    "SessionStart": 10,
}

Groups = list[dict[str, object]]


def _hooks(path: Path) -> dict[str, Groups]:
    data = cast("dict[str, object]", json.loads(path.read_text()))
    return cast("dict[str, Groups]", data["hooks"])


def _handlers(group: dict[str, object]) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", group["hooks"])


@pytest.mark.parametrize("host", sorted(FILES))
def test_each_host_registers_its_events(host: str) -> None:
    assert set(_hooks(FILES[host])) == EXPECTED[host]


@pytest.mark.parametrize("host", sorted(FILES))
def test_every_command_names_host_entry_and_event(host: str) -> None:
    root = "__PLUGIN_ROOT__" if host == "grok" else '"${CLAUDE_PLUGIN_ROOT}'
    timeouts = TIMEOUTS | {"PostToolUse": 10} if host == "codex" else TIMEOUTS
    for event, groups in _hooks(FILES[host]).items():
        assert len(groups) == 1
        group = groups[0]
        if event in TOOL_EVENTS or host == "codex":
            assert group.get("matcher") == "*", (host, event)
        else:
            assert "matcher" not in group, (host, event)
        (handler,) = _handlers(group)
        assert set(handler) == {"type", "command", "timeout"}, (host, event)
        command = str(handler["command"])
        assert command.endswith(" || true"), (host, event)
        command = command.removesuffix(" || true")
        assert command.startswith(f"AGENT_RUNS_HOOK_HOST={host} python3 {root}/{ENTRY}")
        assert command.split()[-1] == event
        assert handler["timeout"] == timeouts[event]


@pytest.mark.parametrize("path", [CLAUDE, CODEX, GROK])
def test_no_hook_fails_closed(path: Path) -> None:
    assert "failClosed" not in path.read_text()


def test_codex_managed_block_matches_the_plugin_hooks() -> None:
    text = CODEX_BLOCK.read_text()
    lines = text.splitlines()
    assert lines[0] == "# agent-ops gate begin"
    assert lines[-1] == "# agent-ops gate end"
    block = cast("dict[str, object]", tomllib.loads(text))
    hooks = cast("dict[str, Groups]", block["hooks"])
    plugin = _hooks(CODEX)
    assert set(hooks) == set(plugin)
    for event, groups in hooks.items():
        (group,) = groups
        (handler,) = _handlers(group)
        (expected,) = _handlers(plugin[event][0])
        assert group.get("matcher") == "*"
        assert handler["timeout"] == expected["timeout"]
        command = str(handler["command"]).replace("__PLUGIN_ROOT__", "ROOT")
        wanted = str(expected["command"]).replace('"${CLAUDE_PLUGIN_ROOT}', "ROOT")
        assert command == wanted.replace(f'{ENTRY}"', ENTRY)


def test_entry_file_exists() -> None:
    assert (ROOT / ENTRY).is_file()
    assert re.search(r"agent_ops\.hook", (ROOT / ENTRY).read_text())


@pytest.mark.skipif(sys.platform == "win32", reason="the hook needs sh and fcntl")
@pytest.mark.parametrize("mode", ["", "enforce"])
def test_agy_package_guards_a_leader_question(tmp_path: Path, mode: str) -> None:
    """Run the shipped agy command on the payload agy 1.6.2 sent in a scratch home."""
    groups = cast("dict[str, dict[str, Groups]]", json.loads(AGY.read_text()))
    (group,) = groups["agent-ops"]["PreToolUse"]
    assert group["matcher"] == "*"
    (handler,) = _handlers(group)
    if mode:
        config = tmp_path / ".config/agent-ops/config.toml"
        config.parent.mkdir(parents=True)
        _ = config.write_text(f'[guards]\nowner_question_route = "{mode}"\n')
    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "AGENT_RUNS_MODE": "route",
        "AGENT_OPS_DIVISION": "ap",
        "AGENT_RUNS_NO_TICK": "1",
    }
    reply = subprocess.run(
        ["sh", "-c", str(handler["command"])],
        cwd=ROOT,
        env=env,
        input=AGY_QUESTION.read_text(),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
    events = (tmp_path / ".local/state/agent-ops/events.jsonl").read_text()
    kinds = [json.loads(line)["kind"] for line in events.splitlines()]
    assert [k for k in kinds if k.startswith("guard-")] == [
        "guard-deny" if mode else "guard-would-deny"
    ]
    assert (json.loads(reply)["decision"] if reply else "") == ("deny" if mode else "")
