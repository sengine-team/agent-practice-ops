"""Spawn and brief a dedicated per-project ``route`` session in Herdr."""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_runs.herdr_launch import (
    DEFAULT_PERMISSIONS,
    LaunchOptions,
    PermSpec,
    as_perm_spec,
    prompt_agent,
    start_agent,
)
from agent_runs.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from pathlib import Path

    from agent_runs.commands import Runner

_AGENT_NAME_MAX = 32


@dataclass(frozen=True)
class RouteSpec:
    """Parameters for spawning a dedicated per-project ``route`` session."""

    run_id: str
    title: str
    goal: str
    repo: Path
    kind: str
    permissions: str | PermSpec = DEFAULT_PERMISSIONS


@dataclass(frozen=True)
class RouteSpawnResult:
    """Outcome of spawning a ``route`` session in ``agent-runs:<project>``."""

    name: str = ""
    workspace: str = ""
    pane: str = ""
    brief: str = ""
    waiting_on_prompt: bool = False
    trust_approved: bool = False
    reused: bool = False
    prompt_error: str = ""
    error: str = ""


def _route_agent_name(run_id: str) -> str:
    digits = re.sub(r"[^0-9a-f]", "", run_id.lower())[-4:]
    return (f"ar-{digits}-route" if digits else "ar-route")[:_AGENT_NAME_MAX]


def _find_workspace_id(herdr: Runner, label: str) -> str:
    listed = herdr(["workspace", "list"])
    if listed.returncode != 0:
        return ""
    raw = loads_object(listed.stdout)
    res = raw.get("result") if raw is not None else None
    rows = res.get("workspaces") if isinstance(res, JsonObject) else None
    if not is_list(rows):
        return ""
    for item in rows:
        if isinstance(item, JsonObject) and item.get("label") == label:
            ws_id = item.get("workspace_id")
            if isinstance(ws_id, str) and ws_id:
                return ws_id
    return ""


def _find_live_route(herdr: Runner, ws_id: str) -> tuple[str, str]:
    if not ws_id:
        return "", ""
    listed = herdr(["agent", "list"])
    if listed.returncode != 0:
        return "", ""
    raw = loads_object(listed.stdout)
    res = raw.get("result") if raw is not None else None
    rows = res.get("agents") if isinstance(res, JsonObject) else None
    if not is_list(rows):
        return "", ""
    for item in rows:
        if not isinstance(item, JsonObject) or item.get("workspace_id") != ws_id:
            continue
        name = item.get("name")
        pane = item.get("pane_id")
        if (
            isinstance(name, str)
            and (name.endswith("-route") or name == "ar-route")
            and isinstance(pane, str)
            and pane
        ):
            return name, pane
    return "", ""


def _route_brief(spec: RouteSpec) -> str:
    goal_note = f" Description: {spec.goal}." if spec.goal.strip() else ""
    return (
        f'You are the `route` session for "{spec.title}" ({spec.run_id}) '
        f"in {spec.repo}.{goal_note} Coordinate only: do not edit product code or "
        "run deploys/migrations directly — delegate work to workers (`agent-runs "
        "spawn` / `agent-runs tick --wake` or subagents), track progress with "
        "`agent-runs status`, and surface open owner decisions one at a time."
    )


def _open_route_pane(
    herdr: Runner, spec: RouteSpec, ws_id: str
) -> tuple[str, str, str]:
    label = f"agent-runs:{spec.repo.name}"
    env_args = [
        "--no-focus",
        "--env",
        f"AGENT_RUNS_RUN_ID={spec.run_id}",
        "--env",
        "AGENT_RUNS_MODE=route",
    ]
    cmd = (
        [
            *("tab", "create", "--workspace", ws_id, "--cwd", str(spec.repo)),
            *("--label", "route", *env_args),
        ]
        if ws_id
        else [
            "workspace",
            "create",
            "--cwd",
            str(spec.repo),
            "--label",
            label,
            *env_args,
        ]
    )
    made = herdr(cmd)
    if made.returncode != 0:
        return "", "", f"Could not open route pane in herdr: {made.stderr.strip()}"
    root_pane = json.loads(made.stdout or "{}").get("result", {}).get("root_pane", {})
    return (
        str(root_pane.get("workspace_id", ws_id)),
        str(root_pane.get("pane_id", "")),
        "",
    )


def _tag_route(herdr: Runner, spec: RouteSpec, ws_id: str, pane: str) -> None:
    _ = herdr(
        [
            *("workspace", "report-metadata", "--source", "agent-runs"),
            *("--token", "managed=agent-runs", "--token", f"project={spec.repo.name}"),
            *("--token", f"run={spec.run_id}", ws_id),
        ]
    )
    _ = herdr(
        [
            *("pane", "report-metadata", "--source", "agent-runs"),
            *("--title", f"route: {spec.title}", "--token", "managed=agent-runs"),
            *("--token", f"run={spec.run_id}", "--token", "mode=route", pane),
        ]
    )


def spawn_route(herdr: Runner, spec: RouteSpec) -> RouteSpawnResult:
    """Reuse an existing project ``route`` session, or start and brief one."""
    ws_id = _find_workspace_id(herdr, f"agent-runs:{spec.repo.name}")
    live_name, live_pane = _find_live_route(herdr, ws_id)
    brief = _route_brief(spec)
    if live_name and live_pane:
        _tag_route(herdr, spec, ws_id, live_pane)
        prompt_err = prompt_agent(herdr, live_name, brief)
        return RouteSpawnResult(
            name=live_name,
            workspace=ws_id,
            pane=live_pane,
            brief=brief,
            reused=True,
            prompt_error=prompt_err,
        )
    ws_id, pane, open_err = _open_route_pane(herdr, spec, ws_id)
    if open_err:
        return RouteSpawnResult(error=open_err)
    _tag_route(herdr, spec, ws_id, pane)
    name = _route_agent_name(spec.run_id)
    launched = start_agent(
        herdr,
        LaunchOptions(
            name=name,
            kind=spec.kind,
            pane=pane,
            approve_trust=True,
            use_default_agy_model=True,
            permissions=as_perm_spec(spec.permissions, default_role="route"),
        ),
    )
    if launched.error:
        return RouteSpawnResult(
            name=name, workspace=ws_id, pane=pane, error=launched.error
        )
    if launched.waiting_on_prompt:
        return RouteSpawnResult(
            name=name,
            workspace=ws_id,
            pane=pane,
            brief=brief,
            waiting_on_prompt=True,
            trust_approved=launched.trust_approved,
        )
    prompt_err = prompt_agent(herdr, name, brief)
    return RouteSpawnResult(
        name=name,
        workspace=ws_id,
        pane=pane,
        brief=brief,
        trust_approved=launched.trust_approved,
        prompt_error=prompt_err,
    )


def format_route_lines(spec: RouteSpec, res: RouteSpawnResult) -> list[str]:
    """Human-readable output lines for a spawned route session."""
    if res.reused:
        return [
            f'Run "{spec.title}" ({spec.run_id}): reused existing route session '
            f"{res.name} in {res.workspace} / {res.pane}."
        ]
    if res.waiting_on_prompt:
        return [
            f'Run "{spec.title}" ({spec.run_id}): route pane {res.pane} ({res.name}) '
            "is waiting on a startup prompt that only the owner can answer.",
            f"After answering it, send the brief with: herdr agent prompt "
            f"{res.name} {shlex.quote(res.brief)}",
        ]
    trust_note = " (approved folder trust)" if res.trust_approved else ""
    return [
        f'Run "{spec.title}" ({spec.run_id}): started route session '
        f"{res.name} ({spec.kind}) in {res.workspace} / {res.pane}{trust_note}."
    ]
