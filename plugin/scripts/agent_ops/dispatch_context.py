"""Prepare a dispatch pane, write its brief, and record its launch."""

from __future__ import annotations

import json
import re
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
    prompts,
    sprawl_approvals,
)
from agent_ops.dispatch_stale import finished as finished

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner


from agent_ops.dispatch_worker_brief import DispatchContext as DispatchContext
from agent_ops.dispatch_worker_brief import worker_brief as worker_brief
from agent_ops.dispatch_worker_brief import worker_tab_label as worker_tab_label

FILE_OUTPUT = re.compile(
    r"\b(?:write|save|create|export|store|append)\s+"
    r"(?:[\w-]+\s+){0,8}(?:files?\b|markdown\s+reports?\b|(?:on|to) disk\b|"
    r"[`'\"(]*(?:[~./]|[\w-]+[/\\]|[\w-]+\.\w+\b))",
    re.IGNORECASE,
)


class SupersessionError(OSError):
    def __init__(self, pane: str, detail: str) -> None:
        super().__init__(detail)
        self.pane: str = pane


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
    with divisions.file_lock(lock_path):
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


def _tip_detail(repo: Path, predecessor: str) -> str:
    from agent_ops.gitrun import run_git

    if not re.fullmatch(r"d-[a-zA-Z0-9-]+", predecessor):
        return ""
    tip = run_git(
        str(repo), "rev-parse", "--verify", f"refs/heads/dispatch/{predecessor}"
    )
    # Keep these holds opaque to legacy cleanup until retirement is verified.
    return (
        "retirement_tip=" + tip.strip()
        if tip and re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", tip.strip())
        else ""
    )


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
        "launching": not kind and ctx.mode in {"build", "garden"},
        "write_paths": ctx.write_paths,
        "plan_units": ctx.plan_units,
        "base_commit": ctx.worktree.base_commit if ctx.worktree else ctx.base_commit,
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
        merge_holds.require_pickup(ctx.dispatch_id)
        if ctx.supersedes and (pane or not kind):
            reason = f"superseded by {ctx.dispatch_id}"
            merge_holds.add_holds(
                [
                    merge_holds.new_hold(
                        old,
                        reason,
                        "lead",
                        source=ctx.dispatch_id,
                        detail=_tip_detail(ctx.repo, old),
                    )
                    for old in dict.fromkeys(ctx.supersedes)
                ]
            )
        divisions.atomic_write(path, f"{json.dumps(data)}\n")
    except (OSError, merge_holds.HoldStoreError) as exc:
        raise SupersessionError(pane, str(exc)) from exc


def provisional_local(
    ident: str, row: Mapping[str, object], *, bound: bool = False
) -> bool:
    """Recognize a local launch record with no worker binding or prompt."""
    launch = tuple(map(row.get, ("machine", "agent", "agent_kind", "pane")))
    prompt = prompts.prompts_dir() / f"dispatch-{ident}.md"
    return all((not bound, launch == ("local", "", "", ""), not prompt.exists()))


def archivable_remote(row: Mapping[str, object], *, remote_status: str | None) -> bool:
    """Recognize a closed or incomplete remote launch record safe to archive."""
    machine = row.get("machine")
    if not isinstance(machine, str) or not machine or machine == "local":
        return False
    if row.get("launching") is True or remote_status == "active":
        return False
    return remote_status == "closed" or row.get("agent_kind") in ("", "failed")
