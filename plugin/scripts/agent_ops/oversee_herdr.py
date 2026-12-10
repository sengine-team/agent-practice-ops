"""Low-level Herdr CLI and Unix-socket helpers for general and division oversee workspaces."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    herdr_launch,
    herdr_verify,
    pane_tmp,
    prompt_snapshot,
    prompts,
    rotate,
    rotate_herdr,
)
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.oversee_target import (
    OverseeError,
    OverseeTarget,
    general_target,
    herdr,
    herdr_json,
)
from agent_ops.quota_select import pick_oversee

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner


@dataclass(frozen=True)
class LaunchTarget:
    """Bundle of workspace, pane, host kind, permissions, and oversee target."""

    ws_id: str
    pane_id: str
    kind: str
    permissions: str | herdr_launch.PermSpec = herdr_launch.DEFAULT_PERMISSIONS
    target: OverseeTarget | None = None
    extra_args: tuple[str, ...] = ()
    reopen: herdr_verify.Reopen | None = None  # where a stuck Codex leader moves


def _list_field(runner: Runner, args: Sequence[str], key: str) -> list[JsonObject]:
    data = herdr_json(args, runner)
    result = data.get("result")
    rows = result.get(key) if isinstance(result, JsonObject) else None
    return [r for r in rows if isinstance(r, JsonObject)] if is_list(rows) else []


def find_workspace(
    runner: Runner, target: OverseeTarget | None = None
) -> tuple[str | None, int | None]:
    """Return ``(workspace_id, index)`` for ``target`` (default: general oversee)."""
    spec = general_target() if target is None else target
    rows = _list_field(runner, ["workspace", "list"], "workspaces")
    for wanted in (spec.workspace_label, *spec.legacy_labels):
        for index, raw in enumerate(rows):
            if raw.get("label") == wanted and (ws := raw.get("workspace_id")):
                return str(ws), index
    return None, None


def find_live_agent(
    runner: Runner, target: OverseeTarget | None = None
) -> tuple[str | None, str | None]:
    """Return ``(workspace_id, pane_id)`` when ``target``'s agent is alive."""
    spec = general_target() if target is None else target
    accepted = {spec.agent_name, *spec.legacy_agents}
    for raw in _list_field(runner, ["agent", "list"], "agents"):
        if raw.get("name") in accepted and (ws := raw.get("workspace_id")):
            pane = raw.get("pane_id")
            return str(ws), str(pane) if pane else None
    return None, None


def _root_field(data: JsonObject, key: str) -> str:
    res = data.get("result")
    if isinstance(res, JsonObject):
        for obj in (res.get("root_pane"), res):
            val = obj.get(key) if isinstance(obj, JsonObject) else None
            if isinstance(val, str) and val:
                return val
    raise OverseeError(f"herdr did not return result.root_pane.{key}")


def env_flags(env: Sequence[tuple[str, str]]) -> list[str]:
    return [part for key, val in env for part in ("--env", f"{key}={val}")]


def create_or_reopen(
    ws_id: str | None,
    target_cwd: str,
    runner: Runner,
    target: OverseeTarget | None = None,
    *,
    close_existing: bool = True,
) -> tuple[str, str, str]:
    """Create the target oversee workspace or replace existing tab(s) cleanly."""
    spec = general_target() if target is None else target
    tmpdir = pane_tmp.allocate(spec.agent_name)
    tail = [
        "--label",
        spec.workspace_label,
        "--no-focus",
        *env_flags((*spec.env, *pane_tmp.env_pairs(tmpdir))),
    ]
    try:
        if ws_id is None:
            created = herdr_json(
                ["workspace", "create", "--cwd", target_cwd, *tail], runner
            )
            out_ws = _root_field(created, "workspace_id")
            pane_id, action, old_panes = _root_field(created, "pane_id"), "started", []
        else:
            old_panes = (
                herdr_launch.list_oversee_panes(runner, ws_id) if close_existing else []
            )
            _ = runner(["workspace", "rename", ws_id, spec.workspace_label])
            tab = herdr_json(
                ["tab", "create", "--workspace", ws_id, "--cwd", target_cwd, *tail],
                runner,
            )
            out_ws, pane_id, action = ws_id, _root_field(tab, "pane_id"), "restarted"
    except Exception:
        pane_tmp.release_unused(tmpdir)
        raise
    pane_tmp.register(pane_id, tmpdir)
    if old_panes:
        herdr_launch.close_superseded_panes(runner, old_panes, pane_id)
    return out_ws, pane_id, action


def launch_agent(spec: LaunchTarget, runner: Runner) -> herdr_verify.VerifiedLaunch:
    """Start a leader; only one past its startup screens gets the prompt and note."""
    target = general_target() if spec.target is None else spec.target
    role = "oversee" if target.pin_top else "route"
    perms = herdr_launch.as_perm_spec(spec.permissions, default_role=role)
    opts = herdr_launch.LaunchOptions(
        target.agent_name,
        spec.kind,
        spec.pane_id,
        spec.extra_args,
        True,
        not spec.extra_args,
        perms,
    )
    launched = herdr_verify.start_leader(runner, opts, spec.reopen, role)
    if launched.error:
        raise OverseeError(launched.error)
    ws_id, pane_id = herdr_verify.where(launched, spec.ws_id, spec.pane_id)
    token = f"role={target.workspace_label}"
    for tk, tid in (("workspace", ws_id), ("pane", pane_id)):
        _ = runner(
            [tk, "report-metadata", "--source", "agent-ops", "--token", token, tid]
        )
    div = dict(target.env).get("AGENT_OPS_DIVISION", "")
    full = prompt_snapshot.render_oversee_prompt(
        target.agent_name, target.brief, division_name=div, runner=runner
    )
    ptr = prompts.prompt_pointer(prompts.write_prompt(target.agent_name, full))
    rotate.record_session_start(target.workspace_label, pane_id)
    if launched.waiting_on_prompt:
        return launched
    _ = herdr(["agent", "prompt", launched.name or target.agent_name, ptr], runner)
    _ = prompts.archive_handoff(target.agent_name)
    return launched


def relaunch_in_workspace(
    spec: rotate_herdr.RelaunchSpec, runner: Runner
) -> tuple[str, str]:
    """Start a replacement on the old engine, or close it, raise, and keep the old one."""
    target = spec.target if isinstance(spec.target, OverseeTarget) else general_target()
    new_ws, pane_id, _ = create_or_reopen(
        spec.ws_id, spec.cwd, runner, target, close_existing=False
    )
    role = "oversee" if target.pin_top else "route"
    kind, extra = pick_oversee(
        role,
        spec.explicit_kind or spec.previous_kind,
        herdr=runner,
        division_agent=target.agent_name,
    )
    perms = (
        spec.permissions
        if isinstance(spec.permissions, (str, herdr_launch.PermSpec))
        else herdr_launch.DEFAULT_PERMISSIONS
    )
    reopen = herdr_verify.TrackedReopen(
        lambda cwd: create_or_reopen(new_ws, cwd, runner, target, close_existing=False)
    )
    try:
        launched = launch_agent(
            LaunchTarget(new_ws, pane_id, kind, perms, target, extra, reopen), runner
        )
        if launched.waiting_on_prompt:
            raise OverseeError(f"{launched.kind} at a startup screen; old leader kept")
    except OverseeError:
        herdr_launch.close_superseded_panes(runner, [pane_id, *reopen.opened])
        raise
    return herdr_verify.started_label(launched), launched.pane or pane_id
