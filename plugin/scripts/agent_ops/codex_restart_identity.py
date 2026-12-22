"""Codex restart identity."""

from __future__ import annotations

from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject, is_list


def snapshot_sessions(snapshot: JsonObject) -> list[JsonObject]:
    raw = snapshot.get("sessions")
    if not is_list(raw) or any(not isinstance(s, JsonObject) for s in raw):
        raise ValueError("Invalid Codex session inventory")
    return [s for s in raw if isinstance(s, JsonObject)]


def snapshot_host(snapshot: JsonObject) -> str:
    host = field(snapshot, "host")
    if not host:
        raise ValueError("Invalid Codex session inventory")
    return host


def _positive_int(row: JsonObject, name: str) -> int:
    value = row.get(name)
    return value if type(value) is int and value > 0 else 0


def restart_reason(
    old: JsonObject, active: list[JsonObject], success: dict[str, float], since: float
) -> str:
    thread = field(old, "session")
    matches = [s for s in active if field(s, "session") == thread]
    if not thread or len(matches) != 1:
        return "unknown, missing or duplicate thread"
    current = matches[0]
    if not _same_launch_identity(old, current):
        return "launch identity missing or changed"
    return (
        _fresh_layout(old, current)
        or _fresh_process(old, current)
        or _exclusive_replacement(old, current, active)
        or _old_identity_detached(old, active)
        or _successful_hook(current, success, thread, since)
    )


def _same_launch_identity(old: JsonObject, current: JsonObject) -> bool:
    return all(
        field(old, key) and field(old, key) == field(current, key)
        for key in ("workspace", "cwd", "model", "effort")
    )


def _fresh_layout(old: JsonObject, current: JsonObject) -> str:
    for key in ("pane", "tab"):
        if (
            not field(old, key)
            or not field(current, key)
            or old.get(key) == current.get(key)
        ):
            return f"no fresh {key}"
    return ""


def _fresh_process(old: JsonObject, current: JsonObject) -> str:
    old_process = _positive_int(old, "process")
    current_process = _positive_int(current, "process")
    if not old_process or not current_process:
        return "missing process identity"
    return "no fresh process" if old_process == current_process else ""


def _exclusive_replacement(
    old: JsonObject, current: JsonObject, active: list[JsonObject]
) -> str:
    if sum(field(s, "pane") == field(current, "pane") for s in active) != 1:
        return "replacement pane shared"
    if sum(field(s, "tab") == field(current, "tab") for s in active) != 1:
        return "replacement tab shared"
    process = _positive_int(current, "process")
    if sum(_positive_int(s, "process") == process for s in active) != 1:
        return "replacement process shared"
    return ""


def _old_identity_detached(old: JsonObject, active: list[JsonObject]) -> str:
    if any(
        s.get("pane") == old["pane"] or s.get("process") == old["process"]
        for s in active
    ):
        return "old Codex process or pane still bound"
    return ""


def _successful_hook(
    current: JsonObject, success: dict[str, float], thread: str, since: float
) -> str:
    if current.get("bound") is not True:
        return "replacement process lacks matching Herdr identity"
    started = current.get("started")
    if (
        isinstance(started, bool)
        or not isinstance(started, (int, float))
        or not since < started <= success.get(thread, 0)
    ):
        return "waiting for a successful hook from the installed bundle"
    return ""
