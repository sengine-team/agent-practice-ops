"""Read structured Codex hook failures and their transcript identities."""

from __future__ import annotations

from pathlib import Path

from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject, is_list, loads_object

REASON = "plugin contents changed; hook approval required"
_LOG_TAIL = 1024 * 1024


def process_bound(group: object, pane: str, source: JsonObject) -> bool:
    """Check inherited Herdr IDs without persisting any process environment."""
    if type(group) is not int or group <= 0:
        return False
    try:
        raw = Path(f"/proc/{group}/environ").read_bytes()
    except OSError:
        return False
    return matches_environment(
        raw, pane, field(source, "tab_id"), field(source, "workspace_id")
    )


def matches_environment(raw: bytes, pane: str, tab: str, workspace: str) -> bool:
    items = raw.split(b"\0")
    for key, expected in (("PANE", pane), ("TAB", tab), ("WORKSPACE", workspace)):
        prefix = f"HERDR_{key}_ID=".encode()
        if not expected or [v for v in items if v.startswith(prefix)] != [
            prefix + expected.encode()
        ]:
            return False
    return True


def object_field(row: JsonObject, name: str) -> JsonObject:
    """Read a nested object from a protocol row."""
    value = row.get(name)
    return value if isinstance(value, JsonObject) else JsonObject()


def session_id(row: JsonObject) -> str:
    """Return the transcript ID Herdr associated with this agent."""
    return field(object_field(row, "agent_session"), "value")


def _trust_error(hook: JsonObject) -> bool:
    entries = hook.get("entries")
    return hook.get("statusMessage") == REASON or (
        is_list(entries)
        and any(
            isinstance(entry, JsonObject)
            and entry.get("kind") == "error"
            and entry.get("text") == REASON
            for entry in entries
        )
    )


def _failed_hook(line: str) -> tuple[str, JsonObject]:
    row = loads_object(line)
    if row is None or row.get("method") != "hook/completed":
        return "", JsonObject()
    params = object_field(row, "params")
    hook = object_field(params, "run")
    if hook.get("status") != "failed" or not _trust_error(hook):
        return "", JsonObject()
    hook["turnId"] = params.get("turnId")
    return field(params, "threadId"), hook


def _plugin(hook: JsonObject) -> str:
    if hook.get("source") != "plugin":
        return ""
    parts = Path(field(hook, "sourcePath")).parts
    for index in range(len(parts) - 5):
        if parts[index : index + 2] == ("plugins", "cache"):
            market, name = parts[index + 2 : index + 4]
            return f"{name}@{market}"
    return field(hook, "pluginId")


def read_events(path: Path) -> dict[str, list[JsonObject]]:
    """Index the recent app-server hook notifications by Codex transcript ID."""
    events: dict[str, list[JsonObject]] = {}
    with path.open("rb") as stream:
        size = stream.seek(0, 2)
        _ = stream.seek(max(0, size - _LOG_TAIL))
        if size > _LOG_TAIL:
            _ = stream.readline()
        for line in stream:
            session, hook = _failed_hook(line.decode(errors="replace"))
            if session and (plugin := _plugin(hook)):
                event = JsonObject(
                    plugin=plugin,
                    event=hook.get("eventName"),
                    source=hook.get("sourcePath"),
                    id=hook.get("id"),
                    at=hook.get("startedAt"),
                    turn=hook.get("turnId"),
                )
                events.setdefault(session, []).append(event)
    return events
