"""Prepare a dispatch pane, write its brief, and record its launch."""

from __future__ import annotations

import json
import re
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_release,
    dispatch_worktree,
    divisions,
    herdr_launch,
    interactive,
    merge_holds,
    pane_tmp,
    projects_root,
    sprawl_approvals,
)
from agent_ops.dispatch_stale import finished as finished

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchMode
    from agent_ops.offload import OffloadHost
    from agent_ops.sidecars import Sidecar


FILE_OUTPUT = re.compile(
    r"\b(?:write|save|create|export|store|append)\s+"
    r"(?:[\w-]+\s+){0,8}(?:files?\b|markdown\s+reports?\b|(?:on|to) disk\b|"
    r"[`'\"(]*(?:[~./]|[\w-]+[/\\]|[\w-]+\.\w+\b))",
    re.IGNORECASE,
)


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
    supersedes: str = ""
    priority: str = ""
    design: str = ""
    scope: str = ""


class SupersessionError(OSError):
    def __init__(self, pane: str, detail: str) -> None:
        super().__init__(detail)
        self.pane: str = pane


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
    return (
        f"Dispatched `{ctx.mode}` worker `{ctx.dispatch_id}` in {loc} "
        f"(reports to `{desk}`). Task: {task.strip()}."
        f"{design_note}{scope_note}{readonly_note}{sidecar_note}{wait_note} "
        f"When done or blocked, record a concise brief for division {ctx.div.name}, even if the task names another, with: "
        f"`agent-ops brief add --division {ctx.div.name} --repo {ctx.repo.name} "
        f'--run {ctx.dispatch_id} --severity info|decision|blocker --title "<short>" '
        '--summary "<result>"`.'
    )


def open_pane(herdr: Runner, ctx: DispatchContext) -> tuple[str, str, str]:
    hook_mode = "research" if ctx.mode == "investigate" else ctx.mode
    cwd = ctx.launch_cwd or (
        ctx.worktree.worktree if ctx.worktree is not None else str(ctx.repo)
    )
    tmpdir = None if ctx.launch_cwd else pane_tmp.allocate(ctx.dispatch_id)
    env_pairs = [
        ("AGENT_OPS_DIVISION", ctx.div.name),
        ("AGENT_RUNS_DIVISION", ctx.div.name),
        ("AGENT_OPS_DISPATCH_ID", ctx.dispatch_id),
        ("AGENT_OPS_REPO", ctx.repo.name),
        ("AGENT_OPS_MODE", hook_mode),
        ("AGENT_RUNS_MODE", hook_mode),
        *dispatch_worktree.worktree_env(ctx.worktree),
        *dispatch_release.release_env(ctx.release),
        *projects_root.env_pairs(
            ctx.offload_host.repo_root if ctx.offload_host else ""
        ),
        *(pane_tmp.env_pairs(tmpdir) if tmpdir is not None else ()),
        *sprawl_approvals.env_pairs(ctx.repo, Path(cwd), remote=bool(ctx.launch_cwd)),
    ]
    if ctx.sidecar is not None and not ctx.launch_cwd:
        env_pairs.append(("AGENT_OPS_SIDECAR", str(ctx.sidecar.dir)))
    if ctx.int_spec is not None:
        ws, pane, err = interactive.open_interactive_pane(
            herdr, ctx.int_spec, env_pairs
        )
        if tmpdir is not None:
            pane_tmp.finalize(pane, tmpdir)
        fallback = "" if pane else "Could not identify the interactive worker pane."
        return ws, pane, err or fallback
    return _open_worker_tab(herdr, ctx, cwd, env_pairs, tmpdir)


def _open_worker_tab(
    herdr: Runner,
    ctx: DispatchContext,
    cwd: str,
    env_pairs: list[tuple[str, str]],
    tmpdir: Path | None,
) -> tuple[str, str, str]:
    ws_label = divisions.worker_workspace_label(ctx.div)
    general = ws_label == divisions.GENERAL_WORKER_LABEL
    env_args = ["--no-focus", *(f for k, v in env_pairs for f in ("--env", f"{k}={v}"))]
    lock_path = divisions.state_path() / "locks" / ws_label
    lock = divisions.file_lock(lock_path) if general else nullcontext()
    with lock:
        labels = divisions.worker_workspace_labels(ctx.div)
        ws_id = interactive.find_workspace_id(herdr, *labels)
        if general and ws_id is None:
            if tmpdir is not None:
                pane_tmp.release_unused(tmpdir)
            return "", "", f"Could not list Herdr workspaces to locate {ws_label}."
        tab_label = worker_tab_label(ctx, ws_label, sole=not ws_id)
        cmd = (
            ["tab", "create", "--workspace", ws_id, "--label", tab_label]
            if ws_id
            else ["workspace", "create", "--label", ws_label]
        )
        made = herdr([*cmd, "--cwd", cwd, *env_args])
    if made.returncode != 0:
        if tmpdir is not None:
            pane_tmp.release_unused(tmpdir)
        return "", "", f"could not open worker pane: {made.stderr.strip()}"
    out_ws, pane = interactive.pane_root(made.stdout, ws_id or "")
    if tmpdir is not None:
        pane_tmp.finalize(pane, tmpdir)
    herdr_launch.label_pane(herdr, made.stdout, pane, tab_label, rename_tab=not ws_id)
    err = "" if pane else f"Could not identify the worker pane in {ws_label}."
    return out_ws, pane, err


def record_launch(
    ctx: DispatchContext, agent: str, kind: str, pane: str, model: str | None
) -> None:
    """Persist the host and model that actually launched for this dispatch."""
    path = divisions.state_path() / "dispatches" / f"{ctx.dispatch_id}.json"
    data = {
        "dispatch_id": ctx.dispatch_id,
        "division": ctx.div.name,
        "repo": str(ctx.repo),
        "mode": ctx.mode,
        "task": ctx.task,
        "agent": agent,
        "agent_kind": kind,
        "model": model,
        "pane": pane,
        "machine": ctx.machine,
        "priority": ctx.priority,
        "keep_local_reason": ctx.keep_local_reason,
        "estimate": ctx.estimate or {},
    }
    try:
        divisions.atomic_write(path, f"{json.dumps(data)}\n")
        if pane and (old := ctx.supersedes):
            reason = f"superseded by {ctx.dispatch_id}"
            hold = merge_holds.new_hold(old, reason, "lead", source=ctx.dispatch_id)
            _ = merge_holds.add_hold(hold)
    except (OSError, merge_holds.HoldStoreError) as exc:
        raise SupersessionError(pane, str(exc)) from exc
