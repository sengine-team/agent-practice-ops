"""Read Herdr agents and workspaces for division status and the dashboard."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.commands import make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner


def _herdr_list(herdr: Runner, kind: str) -> tuple[bool, list[JsonObject]]:
    res = herdr([kind, "list"])
    parsed = loads_object(res.stdout) if res.returncode == 0 else None
    result = parsed.get("result") if parsed is not None else None
    rows = result.get(f"{kind}s") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return False, []
    objects = [row for row in rows if isinstance(row, JsonObject)]
    return len(objects) == len(rows), objects


def _inventory(runner: Runner) -> tuple[bool, bool, list[JsonObject], list[JsonObject]]:
    agents_ok, agents = _herdr_list(runner, "agent")
    workspaces_ok, workspaces = _herdr_list(runner, "workspace")
    return agents_ok, workspaces_ok, agents, workspaces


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
    ok_a, ok_w, agents, workspaces = _inventory(runner)
    return (
        ok_a and ok_w,
        _parse_live_agents(agents),
        _parse_workspaces(workspaces),
        frozenset(divisions.working_runs(agents)) if ok_a else None,
    )


def _dashboard_worker(row: JsonObject, scope: Mapping[str, str]) -> JsonObject:
    pane = row["pane_id"]
    return JsonObject(
        id=pane,
        label=row.get("name") or pane,
        state=row.get("agent_status"),
        division=scope.get(str(row.get("workspace_id")), ""),
        run_id=next(iter(divisions.working_runs([row])), None),
    )


def _dashboard_division(
    div: divisions.Division,
    states: Mapping[str, tuple[str, str, str]],
    workspaces: Mapping[str, str],
) -> JsonObject:
    leader = states.get(divisions.agent_name(div))
    sleeping = any(
        label in workspaces for label in divisions.leader_workspace_labels(div)
    )
    state = leader[0] if leader else "sleeping" if sleeping else "stopped"
    return JsonObject(id=div.name, label=div.name, leader_state=state)


def dashboard_herdr() -> dict[str, list[JsonObject]]:
    runner = make_runner("herdr", seconds=0.75)
    ok_agents, ok_workspaces, agents, workspaces = _inventory(runner)
    if not (ok_agents and ok_workspaces):
        raise OSError("Herdr inventory is unavailable")
    loaded = divisions.load_divisions().values()
    live = _parse_live_agents(agents)
    labels = _parse_workspaces(workspaces)
    leader_panes = {
        live[name][2] for div in loaded if (name := divisions.agent_name(div)) in live
    }
    scope = {
        labels[label]: div.name
        for div in loaded
        for label in divisions.worker_workspace_labels(div)
        if label in labels
    }
    return {
        "divisions": [_dashboard_division(div, live, labels) for div in loaded],
        "workers": [
            _dashboard_worker(row, scope)
            for row in agents
            if isinstance(pane := row.get("pane_id"), str)
            and pane
            and pane not in leader_panes
        ],
    }
