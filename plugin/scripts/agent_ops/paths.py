"""Where agent-ops keeps its config and state.

The XDG variables are read at call time so tests can change them.
"""

from __future__ import annotations

import os
from pathlib import Path

APP = "agent-ops"


def _base(variable: str, fallback: tuple[str, ...]) -> Path:
    value = os.environ.get(variable)
    if value:
        return Path(value)
    return Path(os.environ.get("HOME") or Path.home()).joinpath(*fallback)


def config_file() -> Path:
    return _base("XDG_CONFIG_HOME", (".config",)) / APP / "config.toml"


def host_file() -> Path:
    """This host's settings, shared by the agent-practice tools."""
    return _base("XDG_CONFIG_HOME", (".config",)) / "agent-practice" / "host.toml"


def state_dir() -> Path:
    return _base("XDG_STATE_HOME", (".local", "state")) / APP


def run_dir(run_id: str) -> Path:
    return state_dir() / "runs" / run_id


def events_file() -> Path:
    return state_dir() / "events.jsonl"


def session_file(session_id: str) -> Path:
    return state_dir() / "sessions" / f"{session_id}.json"
