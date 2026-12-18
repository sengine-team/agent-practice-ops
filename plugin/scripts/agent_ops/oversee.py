"""Manage standing general staff (`oversee`) and division leader (`<short>:ovr`) workspaces."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from agent_ops import (
    divisions,
    divisions_match,
    herdr_launch,
    interactive,
    quota_select,
    relabel,
    rotate,
    rotate_herdr,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.dispatch_cli import cmd_dispatch_args as cmd_dispatch_args
from agent_ops.dispatch_cli import configure_dispatch_parser
from agent_ops.dispatch_worker import resolve_repo
from agent_ops.layout import cmd_layout_args as cmd_layout_args
from agent_ops.layout import configure_layout_parser
from agent_ops.layout import settle_layout as settle_layout
from agent_ops.oversee_herdr import (
    LaunchTarget,
    create_or_reopen,
    find_live_agent,
    find_workspace,
    launch_agent,
    relaunch_in_workspace,
)
from agent_ops.oversee_host import saved_request, standing_host
from agent_ops.oversee_target import (
    OverseeError,
    OverseeTarget,
    division_target,
    find_socket,
    general_target,
    herdr,
    move_workspace_to_top,
)
from agent_ops.oversee_workspace import clean_model
from agent_ops.relabel import cmd_relabel_args as cmd_relabel_args
from agent_ops.relabel import configure_relabel_parser

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping, Sequence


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


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def register_oversee_commands(sub: _SubParsers, kinds: tuple[str, ...]) -> None:
    """Register ``oversee``, ``dispatch``, ``layout``, and ``relabel`` subcommands."""
    configure_parser(sub.add_parser("oversee", help="start or focus oversee"), kinds)
    configure_dispatch_parser(sub.add_parser("dispatch", help="dispatch worker"), kinds)
    configure_layout_parser(
        sub.add_parser("layout", help="enforce Herdr sidebar order")
    )
    configure_relabel_parser(
        sub.add_parser("relabel", help="rename managed Herdr tabs and panes")
    )


def configure_parser(cmd: argparse.ArgumentParser, kinds: Sequence[str]) -> None:
    """Add ``agent-ops oversee`` flags to ``cmd``."""
    rotate_herdr.configure_oversee_parser(cmd, kinds, herdr_launch.PERMISSION_LEVELS)


def _resolve_target(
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
    target, div = _resolve_target(cfg.division, loaded)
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
        new_ws, pane_id, action = create_or_reopen(
            ws_id, rotate.default_cwd(cfg.cwd, div), run_cmd, target
        )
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


def cmd_oversee_args(
    args: argparse.Namespace,
    perm_fn: Callable[[str, int, str | None], herdr_launch.PermSpec],
    leaderless: rotate.Leaderless | None = None,
) -> int:
    """Build ``OverseeOptions`` from parsed CLI args and run ``cmd_oversee``."""
    div_raw: object = getattr(args, "division", None)
    div = div_raw if isinstance(div_raw, str) and div_raw else None
    perm_raw: object = getattr(args, "permissions", None)
    perm_override = perm_raw if isinstance(perm_raw, str) else None
    perms = perm_fn("route" if div else "oversee", 1, perm_override)
    opts = OverseeOptions(
        div,
        str(getattr(args, "kind", None) or ""),
        getattr(args, "cwd", None),
        bool(getattr(args, "focus", False)),
        bool(getattr(args, "top_only", False)),
        perms,
        bool(getattr(args, "rotate", False)),
        bool(getattr(args, "force", False)),
        bool(getattr(args, "quota", False)),
        str(getattr(args, "handoff_pane", "")),
        clean_model(getattr(args, "model", None)),
        leaderless,
    )
    return cmd_oversee(opts)


def _rotate_cmd(opts: OverseeOptions) -> int:
    run_cmd, loaded = make_runner("herdr"), divisions.load_divisions()
    opts_model = clean_model(opts.model)

    def _relaunch(
        div_arg: str | None, ws_id: str, old_kind: str, requested: tuple[str, str]
    ) -> tuple[str, str]:
        target, div = _resolve_target(div_arg, loaded)
        saved_kind, saved_model = saved_request(requested)
        explicit_model = opts_model or ("" if opts.kind else saved_model)
        spec = rotate_herdr.RelaunchSpec(
            ws_id,
            rotate.default_cwd(opts.cwd, div),
            target,
            opts.kind or saved_kind,
            opts.use_quota,
            opts.permissions,
            old_kind,
            configured_kind=div.kind if div else "",
            explicit_model=explicit_model,
        )
        return relaunch_in_workspace(spec, run_cmd)

    def _resume(div_arg: str | None, ws_id: str, conversation: str) -> tuple[str, str]:
        target, div = _resolve_target(div_arg, loaded)
        spec = rotate_herdr.RelaunchSpec(
            ws_id,
            rotate.default_cwd(opts.cwd, div),
            target,
            "agy",
            use_quota=False,
            permissions=opts.permissions,
            previous_kind="agy",
            resume_conversation=conversation,
        )
        return relaunch_in_workspace(spec, run_cmd)

    target = (run_cmd, loaded, opts.division)
    lines = (
        rotate.run_handoff_rotation(
            *target,
            rotate.HandoffRotation(opts.handoff_pane, opts.kind, opts_model),
            _relaunch,
        )
        if opts.handoff_pane
        else rotate.run_rotation(
            *target,
            rotate.Rotation(
                _relaunch,
                force=opts.force,
                leaderless=opts.leaderless,
                resume=_resume,
            ),
        )
    )
    if not opts.handoff_pane:
        lines.extend(interactive.sweep_interactive_tabs(run_cmd).lines)
    for line in lines:
        _ = sys.stdout.write(f"{line}\n")
    return 0


def cmd_oversee(opts: OverseeOptions) -> int:
    """CLI entry point for ``agent-ops oversee``."""
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    try:
        if opts.rotate or opts.handoff_pane:
            return _rotate_cmd(opts)
        res = ensure_oversee(opts)
    except (OverseeError, quota_select.OverrideError) as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 1
    moved = (" (already at top)", " (moved to top)")[res.moved_to_top]
    top_note = ("", moved)[not opts.division]
    pane_note = f" pane {res.pane_id}" if res.pane_id else ""
    trust_note = " (approved folder trust)" if res.trust_approved else ""
    line = f"{res.label} {res.action}: workspace {res.workspace_id}{pane_note}{top_note}{trust_note}\n"
    _ = sys.stdout.write(line + (f"{res.fallback}\n" if res.fallback else ""))
    if res.waiting_on_prompt:
        _ = sys.stdout.write(
            f"Pane {res.pane_id} is waiting on a startup prompt that only the "
            f"owner can answer; answer it there to finish starting {res.label}.\n"
        )
    return 0
