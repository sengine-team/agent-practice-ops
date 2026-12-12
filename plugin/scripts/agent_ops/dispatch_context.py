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
    interactive,
    pane_tmp,
    sprawl_approvals,
)

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchMode
    from agent_ops.sidecars import Sidecar


FILE_OUTPUT = re.compile(
    r"\b(?:write|save|create|export|store|append)\s+"
    r"(?:[\w-]+\s+){0,8}(?:files?\b|markdown\s+reports?\b|(?:on|to) disk\b|"
    r"[`'\"(]*(?:[~./]|[\w-]+[/\\]|[\w-]+\.\w+\b))",
    re.IGNORECASE,
)


_TASK_LABEL_MAX = 64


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


def _task_descriptor(task: str) -> str:
    first_line = next((ln.strip() for ln in task.splitlines() if ln.strip()), "")
    collapsed = " ".join(first_line.split())
    if len(collapsed) <= _TASK_LABEL_MAX:
        return collapsed.rstrip(".,;:")
    clipped = (
        collapsed[:_TASK_LABEL_MAX].rsplit(" ", 1)[0] or collapsed[:_TASK_LABEL_MAX]
    )
    return clipped.rstrip(".,;:")


def worker_tab_label(ctx: DispatchContext, prefix: str = "") -> str:
    """Build a full descriptive Herdr tab label for a dispatched worker."""
    explicit = " ".join(ctx.name.split())
    descriptor = explicit or _task_descriptor(ctx.task)
    if not descriptor:
        return f"{prefix}{ctx.repo.name}:{ctx.mode}"
    return f"{prefix}{ctx.repo.name}: {descriptor} ({ctx.mode})"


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
        if ctx.sidecar is not None
        else ""
    )
    loc = ctx.worktree.worktree if ctx.worktree is not None else ctx.repo
    desk = divisions.workspace_label(None if ctx.div.name == "oversee" else ctx.div)
    return (
        f"Dispatched `{ctx.mode}` worker `{ctx.dispatch_id}` in {loc} "
        f"(reports to `{desk}`). Task: {task.strip()}."
        f"{readonly_note}{sidecar_note}{wait_note} "
        "When done or blocked, record a concise brief for your division with: "
        f"`agent-ops brief add --division {ctx.div.name} --repo {ctx.repo.name} "
        f'--run {ctx.dispatch_id} --severity info|decision|blocker --title "<short>" '
        '--summary "<result>"`.'
    )


def open_pane(herdr: Runner, ctx: DispatchContext) -> tuple[str, str, str]:
    hook_mode = "research" if ctx.mode == "investigate" else ctx.mode
    cwd = ctx.worktree.worktree if ctx.worktree is not None else str(ctx.repo)
    tmpdir = pane_tmp.allocate(ctx.dispatch_id)
    env_pairs = [
        ("AGENT_OPS_DIVISION", ctx.div.name),
        ("AGENT_RUNS_DIVISION", ctx.div.name),
        ("AGENT_OPS_DISPATCH_ID", ctx.dispatch_id),
        ("AGENT_OPS_REPO", ctx.repo.name),
        ("AGENT_OPS_MODE", hook_mode),
        ("AGENT_RUNS_MODE", hook_mode),
        *dispatch_worktree.worktree_env(ctx.worktree),
        *dispatch_release.release_env(ctx.release),
        *pane_tmp.env_pairs(tmpdir),
        *sprawl_approvals.env_pairs(ctx.repo, Path(cwd)),
    ]
    if ctx.sidecar is not None:
        env_pairs.append(("AGENT_OPS_SIDECAR", str(ctx.sidecar.dir)))
    if ctx.int_spec is not None:
        out_ws, out_pane, err = interactive.open_interactive_pane(
            herdr, ctx.int_spec, env_pairs
        )
        pane_tmp.finalize(out_pane, tmpdir)
        if not out_pane and not err:
            err = "Could not identify the interactive worker pane."
        return out_ws, out_pane, err
    return _open_worker_tab(herdr, ctx, cwd, env_pairs, tmpdir)


def _open_worker_tab(
    herdr: Runner,
    ctx: DispatchContext,
    cwd: str,
    env_pairs: list[tuple[str, str]],
    tmpdir: Path,
) -> tuple[str, str, str]:
    ws_label = divisions.worker_workspace_label(ctx.div)
    general = ws_label == divisions.GENERAL_WORKER_LABEL
    prefix = divisions.GENERAL_WORKER_TAB_PREFIX if general else ""
    env_args = ["--no-focus", *(f for k, v in env_pairs for f in ("--env", f"{k}={v}"))]
    lock = (
        divisions.file_lock(divisions.state_path() / "locks" / ws_label)
        if general
        else nullcontext()
    )
    with lock:
        ws_id = interactive.find_workspace_id(
            herdr, *divisions.worker_workspace_labels(ctx.div)
        )
        if general and ws_id is None:
            pane_tmp.release_unused(tmpdir)
            return "", "", f"Could not list Herdr workspaces to locate {ws_label}."
        command = (
            ["tab", "create", "--workspace", ws_id]
            if ws_id
            else ["workspace", "create"]
        )
        label = worker_tab_label(ctx, prefix) if ws_id else ws_label
        made = herdr([*command, "--cwd", cwd, "--label", label, *env_args])
    if made.returncode != 0:
        pane_tmp.release_unused(tmpdir)
        return "", "", f"could not open worker pane: {made.stderr.strip()}"
    out_ws, out_pane = interactive.pane_root(made.stdout, ws_id or "")
    pane_tmp.finalize(out_pane, tmpdir)
    err = "" if out_pane else f"Could not identify the worker pane in {ws_label}."
    return out_ws, out_pane, err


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
        "agent": agent,
        "agent_kind": kind,
        "model": model,
        "pane": pane,
    }
    divisions.atomic_write(path, f"{json.dumps(data)}\n")
