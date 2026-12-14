"""Prevent overlapping build/garden dispatches while skipping stale dead records."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_context,
    dispatch_stale,
    dispatch_worktree,
    offload,
    prompts,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_stale import EntryCtx, Probe
    from agent_ops.dispatch_worker import DispatchOptions
    from agent_ops.dispatch_worktree import DispatchWorktree


def repo_root(repo: Path, git: Runner) -> Path:
    top = git(["-C", str(repo), "rev-parse", "--show-toplevel"])
    return Path(top.stdout.strip()).resolve() if top.returncode == 0 else repo


def _check_entry(
    ident: str,
    row: JsonObject,
    wt: DispatchWorktree | None,
    ctx: EntryCtx,
    *,
    reported: bool,
) -> tuple[str, bool]:
    wanted, repo, git, remote, _probe = ctx
    task = prompts.dispatch_task(ident, row.get("task"))
    if task is None:
        return dispatch_stale.stale_or_error(ident, row, wt, ctx), False
    if wanted.isdisjoint(prompts.task_references(task, repo, git)):
        return "", False
    if wt is not None and not dispatch_stale.stale_or_error(
        ident, row, wt, ctx, wt_mode="landed" if reported else "advanced"
    ):
        return "", False
    local = (row.get("machine"), row.get("mode")) == ("local", "garden")
    if (
        not (wt or local or remote.get(ident) == "active")
        or row.get("agent_kind") == ""
    ):
        return dispatch_stale.stale_or_error(ident, row, wt, ctx), False
    return "", True


def overlap(
    opts: DispatchOptions,
    repo: Path,
    git: Runner,
    herdr: Runner | None = None,
    notes: list[str] | None = None,
) -> str:
    wanted = prompts.task_references(opts.task, repo, git)
    if not wanted and not opts.supersedes:
        return ""
    from agent_ops import dispatch_worker

    launches = dispatch_worker.launches(repo, git)
    remote = offload.return_statuses(repo)
    wts = {
        w.dispatch_id: w
        for w in dispatch_worktree.load_worktrees()
        if w.repo == str(repo)
    }
    done = {
        b.run_id
        for b in dispatch_worktree.worker_reports(None)
        if b.severity in {"info", "blocker"}
    }
    herdr_run = dispatch_worker.make_runner("herdr") if herdr is None else herdr
    probe: Probe = (herdr_run, {}, notes)
    ctx: EntryCtx = (wanted, repo, git, remote, probe)
    matches: list[str] = []
    for ident in sorted(launches.keys() | remote.keys() | wts.keys()):
        row, wt, reported = (
            launches.get(ident, JsonObject()),
            wts.get(ident),
            ident in done,
        )
        if dispatch_context.finished(row, wt, reported):
            continue
        err, hit = _check_entry(ident, row, wt, ctx, reported=reported)
        if err:
            return err
        if hit:
            matches.append(ident)
    if matches == ([opts.supersedes] if opts.supersedes else []):
        return ""
    return f"Overlapping dispatch: {', '.join(matches) or 'none'}; --supersedes must name the sole overlap"
