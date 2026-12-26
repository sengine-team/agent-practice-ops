"""Dispatch worker brief."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_release,
    dispatch_worktree,
    divisions,
    interactive,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.dispatch_worker import DispatchMode
    from agent_ops.offload import OffloadHost
    from agent_ops.sidecars import Sidecar


@dataclass(frozen=True)
class DispatchContext:
    repo: Path
    div: divisions.Division
    mode: DispatchMode
    dispatch_id: str
    sidecar: Sidecar | None
    int_spec: interactive.InteractiveSpec | None = None
    worktree: dispatch_worktree.DispatchWorktree | None = None
    release: dispatch_release.ReleaseGrants | None = None
    name: str = ""
    task: str = ""
    launch_cwd: str = ""
    estimate: dict[str, object] | None = None
    machine: str = ""
    offload_host: OffloadHost | None = None
    keep_local_reason: str = ""
    supersedes: tuple[str, ...] = ()
    priority: str = ""
    design: str = ""
    scope: str = ""
    base_commit: str = ""
    write_paths: tuple[str, ...] = ()
    plan_units: tuple[tuple[str, str], ...] = ()


def worker_tab_label(
    ctx: DispatchContext, ws_label: str = "", *, sole: bool = False
) -> str:
    """Return ``<ws_label>`` for a sole tab, or ``<ws_label>-<slug>`` otherwise."""
    target = ws_label or divisions.worker_workspace_label(ctx.div)
    if sole:
        return target
    slug = divisions.worker_tab_slug(ctx.name, ctx.repo.name, ctx.mode)
    return divisions.workspace_tab_label(target, slug)


def worker_brief(ctx: DispatchContext, task: str, kind: str) -> str:
    wait_note = (
        " Run checks in the foreground with `run_command`. If a check runs in the"
        " background, wait for it to finish and read its exit status before ending your turn."
        if kind == "agy"
        else ""
    )
    if ctx.write_paths:
        task += f" Edit only these repository files: {json.dumps(ctx.write_paths)}. Stop and report any required change outside this set."
    if ctx.int_spec is not None:
        return interactive.interactive_brief(ctx.int_spec, task) + wait_note
    readonly_note = (
        dispatch_release.release_note(ctx.release)
        if ctx.release is not None
        else " Read-only investigation/review: do not edit files or run destructive commands."
        if ctx.mode in ("investigate", "review")
        else dispatch_worktree.build_note(ctx.worktree)
    )
    sidecar_note = (
        f" Sidecar dir: {ctx.sidecar.dir} (store plans, notes, and intake files there, "
        "not inside the upstream repo)."
        if ctx.sidecar is not None and not ctx.launch_cwd
        else ""
    )
    loc = ctx.launch_cwd or (
        ctx.worktree.worktree if ctx.worktree is not None else ctx.repo
    )
    design_note = f" Build design: `{ctx.design}`." if ctx.design else ""
    scope_note = (
        f" Build scope: `{ctx.scope}`. If this work outgrows that scope, stop and ask the lead to redispatch it with --design."
        if ctx.scope
        else ""
    )
    desk = divisions.workspace_label(None if ctx.div.name == "oversee" else ctx.div)
    work_note = (
        " Include `--work history` for routine `--severity info` completions without holds."
        if ctx.mode in ("investigate", "review")
        else ""
    )
    return (
        f"Dispatched `{ctx.mode}` worker `{ctx.dispatch_id}` in {loc} "
        f"(reports to `{desk}`). Task: {task.strip()}."
        f"{design_note}{scope_note}{readonly_note}{sidecar_note}{wait_note} "
        f"When done or blocked, record a concise brief for division {ctx.div.name}, even if the task names another, with: "
        f"`agent-ops brief add --division {ctx.div.name} --repo {ctx.repo.name} "
        f'--run {ctx.dispatch_id} --severity info|decision|blocker --title "<short>" '
        f'--summary "<result>"`.{work_note}'
    )
