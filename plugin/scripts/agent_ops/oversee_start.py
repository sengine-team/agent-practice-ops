"""Oversee start."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    divisions_match,
    herdr_launch,
    relabel,
    rotate,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.dispatch_worker import resolve_repo
from agent_ops.oversee_herdr import (
    LaunchTarget,
    create_or_reopen,
    find_live_agent,
    find_workspace,
    launch_agent,
    open_owner_chat,
)
from agent_ops.oversee_host import standing_host
from agent_ops.oversee_target import (
    OverseeError,
    OverseeTarget,
    division_target,
    find_socket,
    general_target,
    herdr,
    move_workspace_to_top,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


@dataclass(frozen=True)
class OverseeOptions:
    """Options controlling ``ensure_oversee``."""

    division: str | None = None
    kind: str = ""
    cwd: str | None = None
    focus: bool = False
    top_only: bool = False
    permissions: str | herdr_launch.PermSpec = herdr_launch.DEFAULT_PERMISSIONS
    rotate: bool = False
    force: bool = False
    use_quota: bool = False
    handoff_pane: str = ""
    model: str = ""
    leaderless: rotate.Leaderless | None = None
    owner_chat: Callable[[str], str] | None = None


@dataclass(frozen=True)
class OverseeResult:
    """Outcome of ensuring or moving an oversee workspace."""

    action: str
    workspace_id: str
    pane_id: str | None
    moved_to_top: bool
    label: str = "oversee"
    waiting_on_prompt: bool = False
    trust_approved: bool = False
    fallback: str = ""


def resolve_target(
    division_query: str | None,
    loaded: Mapping[str, divisions.Division],
) -> tuple[OverseeTarget, divisions.Division | None]:
    if not division_query:
        return general_target(), None
    matched = divisions.find_division(division_query, loaded)
    if matched is not None:
        return division_target(matched, loaded), matched
    try:
        repo = resolve_repo(division_query)
    except ValueError:
        raise OverseeError(
            f"Unknown division or repo {division_query!r}. "
            "Run `agent-ops divisions` to list configured divisions."
        ) from None
    resolved = divisions_match.resolve_division(repo, loaded)
    return division_target(resolved, loaded), resolved


@dataclass(frozen=True)
class _PinContext:
    pin: bool
    env: Mapping[str, str]
    runner: Runner
    move_fn: Callable[[str, str], None]


def _pin_if_needed(ws_id: str, index: int | None, ctx: _PinContext) -> bool:
    if not ctx.pin or index == 0:
        return False
    ctx.move_fn(ws_id, find_socket(ctx.env, ctx.runner))
    return True


def _focus_if(focus: bool, ws_id: str, runner: Runner) -> None:
    if focus:
        _ = relabel.run_relabel(runner, apply=True)
        _ = herdr(["workspace", "focus", ws_id], runner)


def ensure_oversee(
    opts: OverseeOptions | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    runner: Runner | None = None,
    move_fn: Callable[[str, str], None] = move_workspace_to_top,
    configured: Mapping[str, divisions.Division] | None = None,
) -> OverseeResult:
    """Start or restart the general `oversee` desk or a division leader `<short>:ovr`."""
    cfg = OverseeOptions() if opts is None else opts
    env = os.environ if environ is None else environ
    run_cmd = make_runner("herdr") if runner is None else runner
    loaded = divisions.load_divisions() if configured is None else configured
    target, div = resolve_target(cfg.division, loaded)
    pin_ctx = _PinContext(target.pin_top, env, run_cmd, move_fn)
    lock_path = divisions.state_path() / "locks" / f"oversee-{target.agent_name}"
    with divisions.file_lock(lock_path):
        ws_id, ws_index = find_workspace(run_cmd, target)
        if cfg.top_only:
            if ws_id is None:
                raise OverseeError(
                    f"No {target.workspace_label} workspace found. "
                    "Run `agent-ops oversee` to start it."
                )
            moved = _pin_if_needed(ws_id, ws_index, pin_ctx)
            _focus_if(cfg.focus, ws_id, run_cmd)
            return OverseeResult(
                "top", ws_id, None, moved, label=target.workspace_label
            )

        live_ws, live_pane = find_live_agent(run_cmd, target)
        if live_ws is not None:
            target_ws = ws_id or live_ws
            herdr_launch.prune_stale_oversee_panes(run_cmd, target_ws, live_pane)
            moved = _pin_if_needed(target_ws, ws_index, pin_ctx)
            _focus_if(cfg.focus, target_ws, run_cmd)
            return OverseeResult(
                "running", target_ws, live_pane, moved, label=target.workspace_label
            )

        chosen_kind, extra, fallback = standing_host(
            target,
            cfg.kind or (div.kind if div else "") or "",
            cfg.model,
            explicit=bool(cfg.kind),
        )
        fresh = ws_id is None
        ws_id, ws_index = open_owner_chat(
            run_cmd, target, cfg.owner_chat, (ws_id, ws_index)
        )
        new_ws, pane_id, _ = create_or_reopen(
            ws_id, rotate.default_cwd(cfg.cwd, div), run_cmd, target
        )
        action = ("restarted", "started")[fresh]
        moved = _pin_if_needed(
            new_ws, None if action == "started" else ws_index, pin_ctx
        )
        lt = LaunchTarget(
            new_ws,
            pane_id,
            chosen_kind,
            cfg.permissions,
            target,
            extra,
            allow_host_fallback=fallback,
        )
        launched = launch_agent(lt, run_cmd)
        _focus_if(cfg.focus, new_ws, run_cmd)
        return OverseeResult(
            action,
            new_ws,
            pane_id,
            moved,
            target.workspace_label,
            launched.waiting_on_prompt,
            launched.trust_approved,
            launched.fallback,
        )
