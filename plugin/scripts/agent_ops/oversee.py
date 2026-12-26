"""Manage standing general staff (`oversee`) and division leader (`<short>:ovr`) workspaces."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, Protocol

from agent_ops import (
    divisions,
    herdr_launch,
    interactive,
    oversee_host,
    quota_select,
    rotate,
    rotate_herdr,
    workshop_health,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.dispatch_cli import cmd_batch as cmd_batch
from agent_ops.dispatch_cli import cmd_dispatch_args as cmd_dispatch_args
from agent_ops.dispatch_cli import configure_dispatch_parser
from agent_ops.layout import cmd_layout_args as cmd_layout_args
from agent_ops.layout import configure_layout_parser
from agent_ops.layout import settle_layout as settle_layout
from agent_ops.oversee_herdr import (
    LaunchTarget,
    find_live_agent,
    find_workspace,
    launch_agent,
    relaunch_in_workspace,
)
from agent_ops.oversee_host import saved_request, standing_host
from agent_ops.oversee_target import (
    OverseeError,
    division_target,
    herdr,
)
from agent_ops.oversee_target import (
    find_socket as find_socket,
)
from agent_ops.oversee_target import (
    move_workspace_to_top as move_workspace_to_top,
)
from agent_ops.oversee_workspace import clean_model
from agent_ops.relabel import cmd_relabel_args as cmd_relabel_args
from agent_ops.relabel import configure_relabel_parser

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping, Sequence


from agent_ops.oversee_start import OverseeOptions as OverseeOptions
from agent_ops.oversee_start import OverseeResult as OverseeResult
from agent_ops.oversee_start import ensure_oversee as ensure_oversee
from agent_ops.oversee_start import resolve_target as _resolve_target


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def register_oversee_commands(sub: _SubParsers, kinds: tuple[str, ...]) -> None:
    """Register ``oversee``, ``dispatch``, ``layout``, and ``relabel`` subcommands."""
    configure_parser(sub.add_parser("oversee", help="start or focus oversee"), kinds)
    batch = sub.add_parser(
        "dispatch-batch",
        help="dispatch independent argument arrays from JSON stdin concurrently",
    )
    _ = batch.add_argument(
        "--preview",
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="compare declared file and plan claims with active and queued builds without dispatching",
    )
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


def cmd_oversee_args(
    args: argparse.Namespace,
    perm_fn: Callable[[str, int, str | None], herdr_launch.PermSpec],
    leaderless: rotate.Leaderless | None = None,
    owner_chat: Callable[[str], str] | None = None,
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
        owner_chat,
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
        avoid = oversee_host.avoided_kind()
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
            avoid_kind=avoid,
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
        _ = workshop_health.report(workshop_health.stderr, include_watchdog=True)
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


def start_owned_desk(
    owner: tuple[divisions.Division, Mapping[str, divisions.Division]],
    ws: str,
    runner: Runner,
    permissions: str | herdr_launch.PermSpec,
    reserve: Callable[[str], None],
) -> None:
    """Create one replacement under the caller's leader lock without pruning siblings."""
    from agent_ops import pane_tmp
    from agent_ops.oversee_target import leader_env
    from agent_ops.oversee_workspace import env_flags

    div, configured = owner
    target = division_target(div, configured)
    if find_workspace(runner, target)[0] != ws or find_live_agent(runner, target)[0]:
        raise OverseeError("desk workspace or leader changed")
    kind, extra, _ = standing_host(target, div.kind or "", "", explicit=False)
    tmp = pane_tmp.allocate(target.agent_name)
    flags = env_flags((*leader_env(target), *pane_tmp.env_pairs(tmp)))
    reply = herdr(
        [
            "tab",
            "create",
            "--workspace",
            ws,
            "--label",
            target.workspace_label,
            "--cwd",
            rotate.default_cwd(None, div),
            "--no-focus",
            *flags,
        ],
        runner,
    )
    new_ws, pane = interactive.pane_root(reply.stdout, "")
    if not pane or new_ws != ws:
        raise OverseeError("unverified replacement pane")
    reserve(pane)
    pane_tmp.register(pane, tmp)
    launch = LaunchTarget(
        ws, pane, kind, permissions, target, extra, allow_host_fallback=False
    )
    started = launch_agent(launch, runner)
    if started.waiting_on_prompt or started.fallback:
        raise OverseeError("replacement launch needs reconciliation")
