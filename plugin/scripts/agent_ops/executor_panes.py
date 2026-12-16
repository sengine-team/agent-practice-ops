"""Identify managed recovery panes and recheck their Herdr identity."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import division_pause, divisions
from agent_ops.decision_dialog import field
from agent_ops.executor_error_screen import fingerprint
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.commands import Runner

RECOVERY_STORE = "executor-recovery.json"
_STALE_AFTER = 6 * 60 * 60
_RESTING = ("idle", "done")


def recovery_owner(
    row: JsonObject, workspace: str, config: Mapping[str, divisions.Division]
) -> str:
    status = field(row, "agent_status")
    name = field(row, "name")
    if row.get("agent") != "agy" or row.get("interactive_ready") is not True:
        return ""
    if divisions.is_oversee_workspace(workspace):
        return _desk_owner(config, name, workspace) if status in _RESTING else ""
    if status not in (*_RESTING, "working") or not name.startswith(("ao-", "ar-")):
        return ""
    if not divisions.is_worker_workspace(workspace):
        return ""
    return next(
        (
            d.name
            for d in config.values()
            if workspace in divisions.worker_workspace_labels(d)
        ),
        "oversee",
    )


def _desk_owner(
    config: Mapping[str, divisions.Division], name: str, workspace: str
) -> str:
    if name == "oversee" and workspace in ("oversee", "oversee-runs"):
        return "oversee"
    return next(
        (
            d.name
            for d in config.values()
            if name == divisions.agent_name(d)
            and workspace in divisions.leader_workspace_labels(d)
        ),
        "",
    )


def still_current(
    run: Runner, pane: str, original: JsonObject, *, unfocused: bool = False
) -> bool:
    result = run(["agent", "get", pane])
    payload = loads_object(result.stdout) if result.returncode == 0 else None
    envelope = payload.get("result") if payload is not None else None
    current = envelope.get("agent") if isinstance(envelope, JsonObject) else None
    fields = (
        "pane_id",
        "terminal_id",
        "agent",
        "agent_status",
        "state_change_seq",
        "name",
        "workspace_id",
    )
    return (
        isinstance(current, JsonObject)
        and current.get("interactive_ready") is True
        and (not unfocused or current.get("focused") is False)
        and all(current.get(key) == original.get(key) for key in fields)
    )


def read_screen(run: Runner, pane: str) -> str | None:
    result = run(["pane", "read", pane, "--source", "visible", "--lines", "18"])
    return result.stdout if result.returncode == 0 else None


def worker_error_is_current(run: Runner, row: JsonObject) -> bool:
    """Confirm the failed composer and unfocused worker immediately before close."""
    pane = field(row, "pane_id")
    screen = read_screen(run, pane)
    return bool(
        screen and fingerprint(screen) and still_current(run, pane, row, unfocused=True)
    )


def stale_errors(state: Path, now: float) -> dict[str, int]:
    """Return terminal sequences with exhausted errors observed over six hours."""
    held = division_pause.paused()
    return {
        terminal: seq
        for record in divisions.read_json_list(state / RECOVERY_STORE)
        if record.get("escalated") is True
        and field(record, "owner") not in held
        and (terminal := field(record, "terminal"))
        and isinstance(seq := record.get("error_seq"), int)
        and isinstance(since := record.get("first_seen"), (int, float))
        and 0 <= since < now - _STALE_AFTER
    }
