"""Low-level Herdr CLI and Unix-socket helpers for general and division oversee workspaces."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import herdr_launch, prompt_snapshot, prompts, rotate, rotate_herdr
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.oversee_target import (
    AGENT_NAME as AGENT_NAME,
)
from agent_ops.oversee_target import (
    WORKSPACE_LABEL as WORKSPACE_LABEL,
)
from agent_ops.oversee_target import (
    OverseeError as OverseeError,
)
from agent_ops.oversee_target import (
    OverseeTarget,
    general_target,
)
from agent_ops.oversee_target import (
    find_socket as find_socket,
)
from agent_ops.oversee_target import (
    herdr as herdr,
)
from agent_ops.oversee_target import (
    herdr_json as herdr_json,
)
from agent_ops.oversee_target import (
    move_workspace_to_top as move_workspace_to_top,
)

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


def _list_field(runner: Runner, args: Sequence[str], key: str) -> list[object]:
    data = herdr_json(args, runner)
    result = data.get("result")
    rows = result.get(key) if isinstance(result, JsonObject) else None
    return rows if is_list(rows) else []


def find_workspace(
    runner: Runner, target: OverseeTarget | None = None
) -> tuple[str | None, int | None]:
    """Return ``(workspace_id, index)`` for ``target`` (default: general oversee)."""
    spec = general_target() if target is None else target
    rows = _list_field(runner, ["workspace", "list"], "workspaces")
    for wanted in (spec.workspace_label, *spec.legacy_labels):
        for index, raw in enumerate(rows):
            if isinstance(raw, JsonObject) and raw.get("label") == wanted:
                ws_id = raw.get("workspace_id")
                if isinstance(ws_id, str) and ws_id:
                    return ws_id, index
    return None, None


def find_live_agent(
    runner: Runner, target: OverseeTarget | None = None
) -> tuple[str | None, str | None]:
    """Return ``(workspace_id, pane_id)`` when ``target``'s agent is alive."""
    spec = general_target() if target is None else target
    accepted = {spec.agent_name, *spec.legacy_agents}
    for raw in _list_field(runner, ["agent", "list"], "agents"):
        if not isinstance(raw, JsonObject) or raw.get("name") not in accepted:
            continue
        ws_id = raw.get("workspace_id")
        pane_id = raw.get("pane_id")
        if isinstance(ws_id, str) and ws_id:
            return ws_id, pane_id if isinstance(pane_id, str) else None
    return None, None


def _root_pane(data: JsonObject) -> str:
    result = data.get("result")
    root = result.get("root_pane") if isinstance(result, JsonObject) else None
    pane_id = root.get("pane_id") if isinstance(root, JsonObject) else None
    if isinstance(pane_id, str) and pane_id:
        return pane_id
    raise OverseeError("herdr did not return result.root_pane.pane_id")


def _workspace_id(data: JsonObject) -> str:
    result = data.get("result")
    if isinstance(result, JsonObject):
        for obj in (result.get("root_pane"), result):
            if isinstance(obj, JsonObject):
                ws_id = obj.get("workspace_id")
                if isinstance(ws_id, str) and ws_id:
                    return ws_id
    raise OverseeError("herdr did not return result.root_pane.workspace_id")


def _env_flags(env: Sequence[tuple[str, str]]) -> list[str]:
    flags: list[str] = []
    for key, val in env:
        flags.extend(["--env", f"{key}={val}"])
    return flags


def create_or_reopen(
    ws_id: str | None,
    target_cwd: str,
    runner: Runner,
    target: OverseeTarget | None = None,
) -> tuple[str, str, str]:
    """Create the target oversee workspace or add a fresh tab to an existing one."""
    spec = general_target() if target is None else target
    env_args = _env_flags(spec.env)
    if ws_id is None:
        created = herdr_json(
            [
                *("workspace", "create", "--cwd", target_cwd),
                *("--label", spec.workspace_label, "--no-focus", *env_args),
            ],
            runner,
        )
        return _workspace_id(created), _root_pane(created), "started"
    tab = herdr_json(
        [
            *("tab", "create", "--workspace", ws_id, "--cwd", target_cwd),
            *("--label", spec.workspace_label, "--no-focus", *env_args),
        ],
        runner,
    )
    return ws_id, _root_pane(tab), "restarted"


def launch_agent(spec: LaunchTarget, runner: Runner) -> herdr_launch.LaunchResult:
    target = general_target() if spec.target is None else spec.target
    role = "oversee" if target.pin_top else "route"
    for tk, tid in (("workspace", spec.ws_id), ("pane", spec.pane_id)):
        _ = runner(
            [
                tk,
                "report-metadata",
                "--source",
                "agent-ops",
                "--token",
                f"role={target.workspace_label}",
                tid,
            ]
        )
    launch_opts = herdr_launch.LaunchOptions(
        name=target.agent_name,
        kind=spec.kind,
        pane=spec.pane_id,
        extra_args=spec.extra_args,
        approve_trust=True,
        use_default_agy_model=not spec.extra_args,
        permissions=herdr_launch.as_perm_spec(spec.permissions, default_role=role),
    )
    launched = herdr_launch.start_agent(runner, launch_opts)
    for _ in range(3):
        if "agent_pane_busy" not in launched.error:
            break
        time.sleep(0.5)
        launched = herdr_launch.start_agent(runner, launch_opts)
    if launched.error:
        raise OverseeError(launched.error)
    div_name = dict(target.env).get("AGENT_OPS_DIVISION", "")
    full = prompt_snapshot.render_oversee_prompt(
        target.agent_name, target.brief, division_name=div_name
    )
    prompt_path = prompts.write_prompt(target.agent_name, full)
    rotate.record_session_start(target.workspace_label, spec.pane_id)
    if not launched.waiting_on_prompt:
        _ = herdr(
            [
                "agent",
                "prompt",
                launched.name or target.agent_name,
                prompts.prompt_pointer(prompt_path),
            ],
            runner,
        )
    return launched


def relaunch_in_workspace(
    spec: rotate_herdr.RelaunchSpec, runner: Runner
) -> tuple[str, str]:
    target = spec.target if isinstance(spec.target, OverseeTarget) else general_target()
    new_ws, pane_id, _ = create_or_reopen(spec.ws_id, spec.cwd, runner, target)
    role = "oversee" if target.pin_top else "route"
    kind, extra = prompts.pick_oversee_host(
        role,
        spec.explicit_kind or None,
        use_quota=not spec.explicit_kind or spec.use_quota,
    )
    perms = (
        spec.permissions
        if isinstance(spec.permissions, (str, herdr_launch.PermSpec))
        else herdr_launch.DEFAULT_PERMISSIONS
    )
    _ = launch_agent(LaunchTarget(new_ws, pane_id, kind, perms, target, extra), runner)
    return kind, pane_id
