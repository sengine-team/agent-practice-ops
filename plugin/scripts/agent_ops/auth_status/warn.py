"""Daily sign-in warnings: once a day per alarming cell, one cleared notice, one summary."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import paths
from agent_ops.auth_status.model import ALARM_STATES, State
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
    from pathlib import Path

    from agent_ops.auth_status.matrix import HostAuth
    from agent_ops.auth_status.model import ProviderAuth

QUIET_STATES = frozenset({State.UNKNOWN, State.UNREACHABLE, State.UNAVAILABLE})
type Memory = dict[str, dict[str, str]]


def state_file() -> Path:
    """Last state and last warning date per host and provider. No credential data."""
    return paths.state_dir() / "auth-status.json"


def load(path: Path) -> Memory:
    """Read the memory file; a missing or broken file starts fresh."""
    try:
        raw = loads_object(path.read_text(encoding="utf-8"))
    except OSError:
        return {}
    memory: Memory = {}
    if raw is None:
        return memory
    for key, value in raw.items():
        if isinstance(value, JsonObject):
            memory[key] = {k: v for k, v in value.items() if isinstance(v, str)}
    return memory


def save(path: Path, memory: Memory) -> None:
    """Replace the memory file atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    _ = tmp.write_text(
        json.dumps(memory, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    _ = tmp.replace(path)


def _alarm_line(host: str, cell: ProviderAuth) -> str:
    when = f" (expires {cell.expires_at:%Y-%m-%d})" if cell.expires_at else ""
    if cell.state is State.EXPIRING:
        return f"{cell.provider} on {host}: sign-in expires within 7 days{when}"
    return f"{cell.provider} on {host}: sign-in required"


def _step(host: str, cell: ProviderAuth, memory: Memory, today: str) -> str:
    key = f"{host}/{cell.provider}"
    prev = memory.get(key, {})
    if cell.state in QUIET_STATES:
        return ""
    if cell.state in ALARM_STATES:
        memory[key] = {"state": cell.state.value, "warned": today}
        return "" if prev.get("warned") == today else _alarm_line(host, cell)
    memory[key] = {"state": cell.state.value}
    if prev.get("state") in {s.value for s in ALARM_STATES}:
        return f"{cell.provider} on {host}: sign-in cleared"
    return ""


def _summary(rows: Sequence[HostAuth]) -> str:
    quiet = [
        f"{row.host}/{cell.provider}={cell.state.value}"
        for row in rows
        for cell in row.providers
        if cell.state in QUIET_STATES
    ]
    return "auth status unchecked: " + ", ".join(quiet) if quiet else ""


def plan(rows: Sequence[HostAuth], memory: Memory, now: datetime) -> list[str]:
    """Lines to send today; updates ``memory`` in place."""
    today = now.date().isoformat()
    lines = [
        _step(row.host, cell, memory, today) for row in rows for cell in row.providers
    ]
    summary = _summary(rows)
    if summary and memory.get("_summary", {}).get("sent") != today:
        memory["_summary"] = {"sent": today}
        lines.append(summary)
    return [line for line in lines if line]


def signin_target(line: str) -> tuple[str, str] | None:
    """The host and provider an alarm line is about; None for cleared or summary lines."""
    head, sep, tail = line.partition(": sign-in ")
    provider, on, host = head.partition(" on ")
    if not sep or not on or tail.startswith("cleared"):
        return None
    return host, provider
