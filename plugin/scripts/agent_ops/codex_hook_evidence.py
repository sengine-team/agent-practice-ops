"""Read structured Codex hook failures and prepare a same-pane resume command."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.codex_hook_screen import process_info
from agent_ops.decision_dialog import field
from agent_ops.decision_scan import rows_for
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from agent_ops.commands import Runner

REASON = "plugin contents changed; hook approval required"
_SESSION = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_LOG_TAIL = 1024 * 1024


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


def _embedded(info: JsonObject) -> bool:
    processes = info.get("foreground_processes")
    return is_list(processes) and any(
        isinstance(proc, JsonObject)
        and proc.get("name") == "codex"
        and is_list(argv := proc.get("argv"))
        and "--no-daemon" in argv
        for proc in processes
    )


def _empty_composer(screen: str) -> bool:
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    dividers = [index for index, line in enumerate(lines) if line.strip("\u2500") == ""]
    if len(dividers) < 2:
        return False
    composer = lines[dividers[-2] + 1 : dividers[-1]]
    return len(composer) == 1 and composer[0] in (
        "\u203a",
        "\u203a Ask Codex to do anything",
    )


def resume_command(run: Runner, pane: str) -> str:
    """Prepare a resume command only for a resting pane with an empty composer."""
    row = next(
        (item for item in rows_for(run, "agent") or [] if item.get("pane_id") == pane),
        JsonObject(),
    )
    session, cwd = session_id(row), field(row, "cwd")
    if row.get("agent") != "codex" or row.get("agent_status") not in ("idle", "done"):
        raise ValueError(f"{pane} has no idle Codex session")
    if not _SESSION.fullmatch(session) or not Path(cwd).is_absolute():
        raise ValueError(f"{pane} has no saved Codex transcript and working directory")
    if not _embedded(process_info(run, pane)):
        raise ValueError(
            f"{pane} has no foreground Codex process started with --no-daemon"
        )
    screen = run(["pane", "read", pane, "--source", "visible", "--lines", "35"])
    if (
        screen.returncode
        or not _empty_composer(screen.stdout)
        or re.search(
            r"esc to interrupt|background terminal|queued messages?",
            screen.stdout,
            re.IGNORECASE,
        )
    ):
        raise ValueError(
            f"{pane} has a draft, active work or an unrecognized Codex screen"
        )
    return f"cd -- {shlex.quote(cwd)} && codex --no-daemon resume {session}"
