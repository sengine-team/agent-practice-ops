"""Shared hook-driving fixtures for binding and loop regression tests."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import hook, paths
from agent_ops.declare import Run, parse_short
from agent_ops.runs import create_run, load_session

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    import pytest
    from agent_ops.hosts import Host

T = 1_800_000_000.0
MINUTE = 60.0
HOUR = 3600.0


def isolate_hook_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(hook, "progress_stamp", lambda _run, _repos: (0.0, ""))
    config = tmp_path / "config" / "agent-ops" / "config.toml"
    config.parent.mkdir(parents=True)
    _ = config.write_text('mode = "enforce"\n')
    return tmp_path / "state"


def send(
    name: str,
    session: str,
    cwd: Path,
    now: float,
    *,
    host: Host = "claude",
    environ: Mapping[str, str] | None = None,
    **fields: object,
) -> str:
    payload: dict[str, object] = {
        "session_id": session,
        "cwd": str(cwd),
        "prompt_id": "p",
        **fields,
    }
    return hook.handle(
        host, name, payload, environ=environ or {}, now=now, runner=lambda _c: None
    )


def pre(
    session: str,
    cwd: Path,
    now: float,
    tool: str,
    tool_input: Mapping[str, object],
    *,
    host: Host = "claude",
    environ: Mapping[str, str] | None = None,
) -> str:
    return send(
        "PreToolUse",
        session,
        cwd,
        now,
        host=host,
        environ=environ,
        tool_name=tool,
        tool_input=dict(tool_input),
    )


def post_bash(
    session: str, cwd: Path, now: float, command: str, stdout: str, **fields: object
) -> str:
    return send(
        "PostToolUse",
        session,
        cwd,
        now,
        tool_name="Bash",
        tool_input={"command": command},
        tool_response={"stdout": stdout, "stderr": ""},
        **fields,
    )


def bash(session: str, cwd: Path, now: float, command: str, stdout: str) -> str:
    """A whole shell call: its PreToolUse reply, after the PostToolUse ran."""
    reply = pre(session, cwd, now, "Bash", {"command": command})
    if not reply:
        _ = post_bash(session, cwd, now + 1, command, stdout)
    return reply


def edit(
    session: str, cwd: Path, now: float, *, environ: Mapping[str, str] | None = None
) -> str:
    target = {"file_path": str(cwd / "a.py")}
    return pre(session, cwd, now, "Edit", target, environ=environ)


def denied(reply: str) -> bool:
    return reply != ""


def kinds() -> list[str]:
    path = paths.events_file()
    if not path.exists():
        return []
    return [str(json.loads(line)["kind"]) for line in path.read_text().splitlines()]


def run_ids() -> list[str]:
    root = paths.state_dir() / "runs"
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def new_run(text: str = "8h job", now: float = T) -> Run:
    run = parse_short(text, now)
    create_run(run)
    return run


def session_of(session_id: str) -> tuple[str | None, str | None]:
    state = load_session(session_id)
    assert state is not None
    return state.run_id, state.paused_reason
