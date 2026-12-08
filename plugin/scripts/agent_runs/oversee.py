"""Manage the singleton oversee-runs Herdr workspace at the top of the sidebar."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_runs import herdr_launch
from agent_runs.commands import Runner, make_runner
from agent_runs.oversee_herdr import (
    OverseeError,
    create_or_reopen,
    find_live_agent,
    find_socket,
    find_workspace,
    herdr,
    launch_agent,
    move_workspace_to_top,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping, Sequence

DEFAULT_KIND = "agy"


@dataclass(frozen=True)
class OverseeOptions:
    """Options controlling ``ensure_oversee``."""

    kind: str = DEFAULT_KIND
    cwd: str | None = None
    focus: bool = False
    top_only: bool = False
    permissions: str | herdr_launch.PermSpec = herdr_launch.DEFAULT_PERMISSIONS


@dataclass(frozen=True)
class OverseeResult:
    """Outcome of ensuring or moving the oversee-runs workspace."""

    action: str
    workspace_id: str
    pane_id: str | None
    moved_to_top: bool
    waiting_on_prompt: bool = False
    trust_approved: bool = False


def configure_parser(cmd: argparse.ArgumentParser, kinds: Sequence[str]) -> None:
    """Add ``agent-runs oversee`` flags to ``cmd``."""
    _ = cmd.add_argument(
        "--kind",
        choices=kinds,
        default=DEFAULT_KIND,
        help="host kind when starting or restarting oversee-runs",
    )
    _ = cmd.add_argument(
        "--cwd",
        default=None,
        help="working directory for the oversee-runs workspace",
    )
    _ = cmd.add_argument(
        "--focus",
        action="store_true",
        help="focus the oversee-runs workspace after ensuring it",
    )
    _ = cmd.add_argument(
        "--top-only",
        action="store_true",
        help="move an existing oversee-runs workspace to the top without restarting",
    )
    _ = cmd.add_argument(
        "--permissions",
        choices=herdr_launch.PERMISSION_LEVELS,
        default=None,
        help="override host tool-permission level (default from [permissions] config)",
    )


def _default_cwd(cwd: str | None) -> str:
    if cwd:
        return cwd
    projects = Path("/mnt/work/projects")
    return str(projects) if projects.is_dir() else str(Path.cwd())


def _move_if_needed(
    ws_id: str,
    index: int | None,
    environ: Mapping[str, str],
    runner: Runner,
    move_fn: Callable[[str, str], None],
) -> bool:
    if index == 0:
        return False
    move_fn(ws_id, find_socket(environ, runner))
    return True


def ensure_oversee(
    opts: OverseeOptions | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    runner: Runner | None = None,
    move_fn: Callable[[str, str], None] = move_workspace_to_top,
) -> OverseeResult:
    """Start or restart the singleton oversee-runs session and move it to top."""
    cfg = OverseeOptions() if opts is None else opts
    env = os.environ if environ is None else environ
    run_cmd = make_runner("herdr") if runner is None else runner
    ws_id, ws_index = find_workspace(run_cmd)
    if cfg.top_only:
        if ws_id is None:
            raise OverseeError(
                "No oversee-runs workspace found. Run `agent-runs oversee` to start it."
            )
        moved = _move_if_needed(ws_id, ws_index, env, run_cmd, move_fn)
        if cfg.focus:
            _ = herdr(["workspace", "focus", ws_id], run_cmd)
        return OverseeResult("top", ws_id, None, moved)

    live_ws, live_pane = find_live_agent(run_cmd)
    if live_ws is not None:
        target_ws = ws_id or live_ws
        moved = _move_if_needed(target_ws, ws_index, env, run_cmd, move_fn)
        if cfg.focus:
            _ = herdr(["workspace", "focus", target_ws], run_cmd)
        return OverseeResult("running", target_ws, live_pane, moved)

    new_ws, pane_id, action = create_or_reopen(ws_id, _default_cwd(cfg.cwd), run_cmd)
    moved = _move_if_needed(
        new_ws, None if action == "started" else ws_index, env, run_cmd, move_fn
    )
    launched = launch_agent(
        new_ws, pane_id, cfg.kind, run_cmd, permissions=cfg.permissions
    )
    if cfg.focus:
        _ = herdr(["workspace", "focus", new_ws], run_cmd)
    return OverseeResult(
        action,
        new_ws,
        pane_id,
        moved,
        waiting_on_prompt=launched.waiting_on_prompt,
        trust_approved=launched.trust_approved,
    )


def cmd_oversee(
    kind: str,
    cwd: str | None,
    *,
    focus: bool = False,
    top_only: bool = False,
    permissions: str | herdr_launch.PermSpec = herdr_launch.DEFAULT_PERMISSIONS,
) -> int:
    """CLI entry point for ``agent-runs oversee``."""
    try:
        res = ensure_oversee(
            OverseeOptions(
                kind=kind,
                cwd=cwd,
                focus=focus,
                top_only=top_only,
                permissions=permissions,
            )
        )
    except OverseeError as exc:
        _ = sys.stderr.write(f"agent-runs: {exc}\n")
        return 1
    top_note = " (moved to top)" if res.moved_to_top else " (already at top)"
    pane_note = f" pane {res.pane_id}" if res.pane_id else ""
    trust_note = " (approved folder trust)" if res.trust_approved else ""
    _ = sys.stdout.write(
        f"oversee-runs {res.action}: workspace {res.workspace_id}"
        f"{pane_note}{top_note}{trust_note}\n"
    )
    if res.waiting_on_prompt:
        _ = sys.stdout.write(
            f"Pane {res.pane_id} is waiting on a startup prompt that only the "
            "owner can answer; answer it there to finish starting oversee-runs.\n"
        )
    return 0
