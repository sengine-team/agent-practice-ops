"""Spawn and brief a dedicated per-project ``route`` session in Herdr."""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match, pane_tmp
from agent_ops.herdr_launch import (
    DEFAULT_PERMISSIONS,
    LaunchOptions,
    PermSpec,
    as_perm_spec,
    close_superseded_panes,
    list_oversee_panes,
    prompt_agent,
    prune_stale_oversee_panes,
)
from agent_ops.herdr_trust import herdr_rows
from agent_ops.herdr_verify import CODEX_STARTUP_BLOCKED, start_leader, where

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.commands import Runner


@dataclass(frozen=True)
class RouteSpec:
    """Parameters for spawning a standing division leader ``route`` session."""

    run_id: str
    title: str
    goal: str
    repo: Path
    kind: str
    permissions: str | PermSpec = DEFAULT_PERMISSIONS
    extra_args: tuple[str, ...] = ()
    allow_host_fallback: bool = True


@dataclass(frozen=True)
class RouteSpawnResult:
    """Outcome of spawning or reusing a division leader in ``<short>:ovr``."""

    name: str = ""
    workspace: str = ""
    pane: str = ""
    brief: str = ""
    waiting_on_prompt: bool = False
    trust_approved: bool = False
    reused: bool = False
    prompt_error: str = ""
    error: str = ""
    fallback: str = ""
    kind: str = ""  # the host started, when it differs from the spec after a fallback


def _find_workspace_id(herdr: Runner, wanted: tuple[str, ...]) -> str:
    for item in herdr_rows(herdr, ["workspace", "list"], "workspaces"):
        if item.get("label") in wanted:
            ws_id = item.get("workspace_id")
            if isinstance(ws_id, str) and ws_id:
                return ws_id
    return ""


def _is_route_agent(name: object, expected_name: str) -> bool:
    return isinstance(name, str) and (
        name in (expected_name, "ar-route")
        or name.endswith("-route")
        or name.startswith("ovr-")
    )


def _find_live_route(
    herdr: Runner, ws_id: str, expected_name: str = ""
) -> tuple[str, str]:
    if not ws_id:
        return "", ""
    for item in herdr_rows(herdr, ["agent", "list"], "agents"):
        if item.get("workspace_id") != ws_id:
            continue
        name = item.get("name")
        pane = item.get("pane_id")
        if _is_route_agent(name, expected_name) and isinstance(pane, str) and pane:
            return str(name), pane
    return "", ""


def _route_brief(spec: RouteSpec, div: divisions.Division) -> str:
    goal_note = f" Description: {spec.goal}." if spec.goal.strip() else ""
    return (
        f'Division `{div.name}` (`{div.tag}:ovr`): new run "{spec.title}" ({spec.run_id}) '
        f"in {spec.repo}.{goal_note} Coordinate only: do not edit product code or "
        "run deploys/migrations directly — dispatch workers in per-repo "
        "`agent-ops:<repo>` workspaces (`agent-ops spawn` / `agent-ops tick --wake`), "
        "surface decisions directly here using the built-in multiple-choice question tool "
        "(`ask_question` in Antigravity / `AskUserQuestion` where available) rather than only plain chat text, "
        "and record open blockers/decisions via "
        f"`agent-ops brief add --division {div.name} ...` for the `garden` general report."
    )


def _open_route_pane(
    herdr: Runner, div: divisions.Division, ws_id: str
) -> tuple[str, str, str]:
    label = divisions.workspace_label(div)
    target_cwd = str(div.cwd or (div.repos[0] if div.repos else Path.cwd()))
    tmpdir = pane_tmp.allocate(divisions.agent_name(div))
    env_args = [
        *("--no-focus", "--env", f"AGENT_OPS_DIVISION={div.name}"),
        *("--env", f"AGENT_RUNS_DIVISION={div.name}", "--env", "AGENT_RUNS_MODE=route"),
        *pane_tmp.env_flags(tmpdir),
    ]
    cmd = (
        [
            *("tab", "create", "--workspace", ws_id, "--cwd", target_cwd),
            *("--label", label, *env_args),
        ]
        if ws_id
        else [
            *("workspace", "create", "--cwd", target_cwd, "--label", label),
            *env_args,
        ]
    )
    old_panes = list_oversee_panes(herdr, ws_id) if ws_id else []
    if ws_id:
        _ = herdr(["workspace", "rename", ws_id, label])
    made = herdr(cmd)
    if made.returncode != 0:
        pane_tmp.release_unused(tmpdir)
        return "", "", f"Could not open route pane in herdr: {made.stderr.strip()}"
    root_pane = json.loads(made.stdout or "{}").get("result", {}).get("root_pane", {})
    new_pane = str(root_pane.get("pane_id", ""))
    pane_tmp.finalize(new_pane, tmpdir)
    if new_pane:
        close_superseded_panes(herdr, old_panes, new_pane)
    return str(root_pane.get("workspace_id", ws_id)), new_pane, ""


def _tag_route(
    herdr: Runner, spec: RouteSpec, div: divisions.Division, ws_id: str, pane: str
) -> None:
    _ = herdr(
        [
            *("workspace", "report-metadata", "--source", "agent-ops"),
            *("--token", "managed=agent-ops", "--token", f"division={div.name}"),
            *("--token", f"project={spec.repo.name}", ws_id),
        ]
    )
    _ = herdr(
        [
            *("pane", "report-metadata", "--source", "agent-ops"),
            *("--title", f"{divisions.workspace_label(div)}: {spec.title}"),
            *("--token", "managed=agent-ops", "--token", f"division={div.name}"),
            *("--token", "mode=route", pane),
        ]
    )


def _reopener(
    herdr: Runner, spec: RouteSpec, div: divisions.Division, ws_id: str
) -> Callable[[str], tuple[str, str, str]]:
    """Open and tag another leader pane, for a Codex start that has to be replaced."""

    def reopen(_cwd: str) -> tuple[str, str, str]:
        opened = _open_route_pane(herdr, div, ws_id)
        _tag_route(herdr, spec, div, opened[0], opened[1])
        return opened

    return reopen


def spawn_route(herdr: Runner, spec: RouteSpec) -> RouteSpawnResult:
    """Reuse a live division leader (`<short>:ovr`), or start and brief one."""
    loaded = divisions.load_divisions()
    div = divisions_match.resolve_division(spec.repo, loaded)
    label = divisions.workspace_label(div)
    expected_name = divisions.agent_name(div)
    ws_id = _find_workspace_id(herdr, (label, f"ovr:{div.tag}"))
    live_name, live_pane = _find_live_route(herdr, ws_id, expected_name)
    reused_ovr = bool(live_name and live_pane)
    if not live_name:
        lws = _find_workspace_id(
            herdr, (f"agent-ops:{spec.repo.name}", f"agent-runs:{spec.repo.name}")
        )
        lname, lpane = _find_live_route(herdr, lws)
        if lname and lpane:
            ws_id, live_name, live_pane = lws, lname, lpane
    brief = _route_brief(spec, div)
    if live_name and live_pane:
        if reused_ovr:
            prune_stale_oversee_panes(herdr, ws_id, live_pane)
        _tag_route(herdr, spec, div, ws_id, live_pane)
        prompt_err = prompt_agent(herdr, live_name, brief)
        return RouteSpawnResult(
            name=live_name,
            workspace=ws_id,
            pane=live_pane,
            brief=brief,
            reused=True,
            prompt_error=prompt_err,
        )
    ws_id, pane, open_err = _open_route_pane(herdr, div, ws_id)
    if open_err:
        return RouteSpawnResult(error=open_err)
    _tag_route(herdr, spec, div, ws_id, pane)
    launched = start_leader(
        herdr,
        LaunchOptions(
            name=expected_name,
            kind=spec.kind,
            pane=pane,
            extra_args=spec.extra_args,
            approve_trust=True,
            use_default_agy_model=not spec.extra_args,
            permissions=as_perm_spec(spec.permissions, default_role="route"),
            allow_host_fallback=spec.allow_host_fallback,
        ),
        _reopener(herdr, spec, div, ws_id),
    )
    actual_name = launched.name or expected_name
    ws_id, pane = where(launched, ws_id, pane)
    if launched.error:
        if launched.error_code == CODEX_STARTUP_BLOCKED:
            close_superseded_panes(herdr, [pane])
        return RouteSpawnResult(
            name=actual_name, workspace=ws_id, pane=pane, error=launched.error
        )
    if launched.waiting_on_prompt:
        return RouteSpawnResult(
            name=actual_name,
            workspace=ws_id,
            pane=pane,
            brief=brief,
            waiting_on_prompt=True,
            trust_approved=launched.trust_approved,
            fallback=launched.fallback,
        )
    prompt_err = prompt_agent(herdr, actual_name, brief)
    return RouteSpawnResult(
        name=actual_name,
        workspace=ws_id,
        pane=pane,
        brief=brief,
        trust_approved=launched.trust_approved,
        prompt_error=prompt_err,
        fallback=launched.fallback,
        kind=launched.kind,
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
    kind = res.kind or spec.kind
    return [
        f'Run "{spec.title}" ({spec.run_id}): started route session '
        f"{res.name} ({kind}) in {res.workspace} / {res.pane}{trust_note}.",
        *([res.fallback] if res.fallback else []),
    ]
