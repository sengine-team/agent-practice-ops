"""Find and create Herdr workspaces and panes for standing leaders."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import herdr_launch, pane_tmp, quota_select
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.oversee_target import (
    OverseeError,
    OverseeTarget,
    general_target,
    herdr_json,
    leader_env,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.rotate import Leaderless
    from agent_ops.rotate_policy import Leader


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


def mark_leaderless(
    runner: Runner, leader: Leader, division_status: Leaderless | None
) -> Leader:
    if leader.name:
        return leader
    if leader.div_arg is not None:
        status = division_status(runner, leader) if division_status else "leaderless"
    else:
        status = "dropped" if leader.status in {"", "unknown"} else leader.status
    return replace(leader, status=status)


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


def clean_model(raw: object) -> str:
    return raw.strip() if isinstance(raw, str) else ""


def apply_model(
    kind: str, extra: tuple[str, ...], model: str, role: str
) -> tuple[str, ...]:
    """Replace host model flags with ``model`` when explicitly requested."""
    chosen = clean_model(model)
    return quota_select.model_args_for(kind, chosen, role=role) if chosen else extra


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
        *env_flags((*leader_env(spec), *pane_tmp.env_pairs(tmpdir))),
    ]
    try:
        if ws_id is None:
            reply = herdr_json(
                ["workspace", "create", "--cwd", target_cwd, *tail], runner
            )
            out_ws = _root_field(reply, "workspace_id")
            pane_id, action, old_panes = _root_field(reply, "pane_id"), "started", []
        else:
            old_panes = (
                herdr_launch.list_oversee_panes(runner, ws_id) if close_existing else []
            )
            _ = runner(["workspace", "rename", ws_id, spec.workspace_label])
            reply = herdr_json(
                ["tab", "create", "--workspace", ws_id, "--cwd", target_cwd, *tail],
                runner,
            )
            out_ws, pane_id, action = ws_id, _root_field(reply, "pane_id"), "restarted"
    except Exception:
        pane_tmp.release_unused(tmpdir)
        raise
    herdr_launch.label_pane(
        runner, reply, pane_id, spec.workspace_label, rename_tab=ws_id is None
    )
    pane_tmp.register(pane_id, tmpdir)
    if old_panes:
        herdr_launch.close_superseded_panes(runner, old_panes, pane_id)
    return out_ws, pane_id, action
