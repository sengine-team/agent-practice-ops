"""Herdr and run-record collectors for all-division status reports."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import division_ready, divisions, divisions_match
from agent_ops.division_ready_active import division_runs as division_runs
from agent_ops.division_ready_active import num_field
from agent_ops.jsontypes import JsonObject, is_list, loads_object

ReadyScope = division_ready.ReadyScope
load_activity_index = division_ready.load_activity_index
ready_work_items = division_ready.ready_work_items

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner

RECENT_RUN_WINDOW_SECONDS = 24 * 3600.0
_LIVE_RUN_STATUSES = frozenset({"running", "paused", "wrapping-up", "draining"})


def _herdr_list(
    herdr: Runner, args: list[str], key: str
) -> tuple[bool, list[JsonObject]]:
    res = herdr(args)
    if res.returncode != 0:
        return False, []
    parsed = loads_object(res.stdout)
    result = parsed.get("result") if parsed is not None else None
    rows = result.get(key) if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return False, []
    return True, [row for row in rows if isinstance(row, JsonObject)]


def _parse_live_agents(rows: list[JsonObject]) -> dict[str, tuple[str, str, str]]:
    live: dict[str, tuple[str, str, str]] = {}
    for row in rows:
        name, ws_id, pane = row.get("name"), row.get("workspace_id"), row.get("pane_id")
        if isinstance(name, str) and isinstance(ws_id, str) and isinstance(pane, str):
            raw_st = row.get("agent_status")
            st = raw_st if isinstance(raw_st, str) and raw_st else "live"
            live[name] = (st, ws_id, pane)
    return live


def _parse_workspaces(rows: list[JsonObject]) -> dict[str, str]:
    ws_map: dict[str, str] = {}
    for row in rows:
        label, ws_id = row.get("label"), row.get("workspace_id")
        if isinstance(label, str) and isinstance(ws_id, str) and ws_id:
            ws_map[label] = ws_id
    return ws_map


def collect_herdr_state(
    runner: Runner,
) -> tuple[
    bool, dict[str, tuple[str, str, str]], dict[str, str], frozenset[str] | None
]:
    """Query live Herdr agents and workspaces once."""
    ok_a, agents = _herdr_list(runner, ["agent", "list"], "agents")
    ok_w, workspaces = _herdr_list(runner, ["workspace", "list"], "workspaces")
    return (
        ok_a and ok_w,
        _parse_live_agents(agents),
        _parse_workspaces(workspaces),
        frozenset(divisions.working_runs(agents)) if ok_a else None,
    )


def _run_division(raw: JsonObject, loaded: Mapping[str, divisions.Division]) -> str:
    repo = raw.get("units_repo")
    path_str = repo if isinstance(repo, str) and repo else ""
    if not path_str:
        repos = raw.get("repos")
        if is_list(repos) and repos and isinstance(repos[0], str):
            path_str = repos[0]
    if not path_str:
        return ""
    resolved = divisions_match.resolve_division(Path(path_str), loaded)
    return "" if resolved.standalone else resolved.name


def _read_run_record(record: Path) -> JsonObject | None:
    try:
        return loads_object(record.read_text(encoding="utf-8"))
    except OSError:
        return None


def _run_status(raw: JsonObject, observed: bool | None) -> str:
    status = str(raw.get("status") or "unknown")
    if observed or status not in _LIVE_RUN_STATUSES:
        return status
    evidence = (
        "worker inventory unavailable"
        if observed is None
        else "no active worker observed"
    )
    return f"{status}; {evidence}"


def collect_runs(
    root: Path,
    loaded: Mapping[str, divisions.Division],
    moment: float,
    live_runs: frozenset[str] | None,
) -> tuple[dict[str, list[str]], dict[str, list[str]], list[str]]:
    """Group live and recent (24h) runs by division."""
    active: dict[str, list[str]] = {}
    recent: dict[str, list[str]] = {}
    ungrouped: list[str] = []
    for record in sorted((root / "runs").glob("*/run.json"), reverse=True):
        raw = _read_run_record(record)
        if raw is None:
            continue
        rid = str(raw.get("id") or record.parent.name)
        status = _run_status(raw, None if live_runs is None else rid in live_runs)
        label = f"{raw.get('title') or raw.get('goal') or rid} [{status}, {rid}]"
        div_name = _run_division(raw, loaded)
        started = num_field(raw.get("started"))
        is_recent = (
            started is not None and moment - started <= RECENT_RUN_WINDOW_SECONDS
        )
        if status in _LIVE_RUN_STATUSES:
            (active.setdefault(div_name, []) if div_name else ungrouped).append(label)
        elif is_recent and div_name:
            recent.setdefault(div_name, []).append(label)
    return active, recent, ungrouped
