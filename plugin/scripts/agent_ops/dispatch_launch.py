"""Launch one dispatched worker after offload placement succeeds."""

from __future__ import annotations

import os
import time
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_context,
    dispatch_offload,
    dispatch_release,
    dispatch_worktree,
    divisions,
    divisions_match,
    herdr_launch,
    interactive,
    merge_holds,
    offload,
    prompts,
    quota_select,
    sidecars,
    worker_models,
)
from agent_ops.commands import make_runner as make_runner
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult
    from agent_ops.offload import Placement

_Start = tuple[
    tuple[str, ...],
    bool,
    Path,
    Mapping[str, str],
    str,
    interactive.InteractiveSpec | None,
]


_GUARDED = {"build", "garden"}


def repo_root(repo: Path, git: Runner) -> Path:
    top = git(["-C", str(repo), "rev-parse", "--show-toplevel"])
    return Path(top.stdout.strip()).resolve() if top.returncode == 0 else repo


def overlap(opts: DispatchOptions, repo: Path, git: Runner) -> str:
    wanted = prompts.task_references(opts.task, repo, git)
    if not wanted and not opts.supersedes:
        return ""
    from agent_ops import dispatch_worker

    launches = dispatch_worker.launches(repo, git)
    remote = offload.return_statuses(repo)
    worktrees = {
        w.dispatch_id: w
        for w in dispatch_worktree.load_worktrees()
        if w.repo == str(repo)
    }
    done = {
        b.run_id
        for b in dispatch_worktree.worker_reports(None)
        if b.severity in {"info", "blocker"}
    }
    matches: list[str] = []
    for ident in sorted(launches.keys() | remote.keys() | worktrees.keys()):
        row, worktree = launches.get(ident, JsonObject()), worktrees.get(ident)
        if dispatch_context.finished(row, worktree, ident in done):
            continue
        task = prompts.dispatch_task(ident, row.get("task"))
        uncertain = (
            f"Cannot verify dispatch {ident}; task or launch evidence is incomplete"
        )
        if task is None:
            return uncertain
        if wanted.isdisjoint(prompts.task_references(task, repo, git)):
            continue
        local = (row.get("machine"), row.get("mode")) == ("local", "garden")
        active = any((worktree, local, remote.get(ident) == "active"))
        if not all((active, row.get("agent_kind") != "")):
            return uncertain
        matches.append(ident)
    if matches == ([opts.supersedes] if opts.supersedes else []):
        return ""
    return f"Overlapping dispatch: {', '.join(matches) or 'none'}; --supersedes must name the sole overlap"


def run(
    opts: DispatchOptions,
    *,
    runner: Runner | None = None,
    quota_runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
) -> DispatchResult:
    """Spawn one scoped worker into ``<short>:ao`` and send its brief."""
    from agent_ops import dispatch_worker

    repo = dispatch_worker.resolve_repo(opts.repo)
    job = (opts.task, opts.mode, repo)
    chosen = dispatch_offload.launch_machine(opts.machine, opts.interactive, job)
    if opts.dry_run:
        if refusal := dispatch_worker.duplicate_error(opts, repo):
            return dispatch_offload.placement_result(repo, opts, refusal)
        summary, error = dispatch_offload.dry_run_result(chosen, opts, repo)
        return dispatch_offload.placement_result(repo, opts, error, summary)
    herdr_runner = dispatch_worker.make_runner("herdr") if runner is None else runner
    place, herdr, place_err = dispatch_offload.place_launch(
        chosen[0], opts.workload, opts.mode, (repo, opts.gpu), herdr_runner
    )
    if opts.interactive and place.remote:
        place_err = (
            place_err or "interactive dispatch cannot launch on a remote offload host"
        )
    if place_err:
        estimate = offload.estimate_workload(
            repo, opts.mode, opts.workload, gpu=opts.gpu
        )
        return dispatch_offload.placement_result(
            repo,
            opts,
            place_err,
            estimate.summary(dispatch_offload.summary_machine(place)),
        )
    place = replace(place, keep_local_reason=chosen[1])
    git = make_runner("git")
    guard_repo = repo_root(repo, git) if opts.mode in _GUARDED else None
    lock = dispatch_worktree.dispatch_lock(guard_repo) if guard_repo else nullcontext()
    with lock:
        error = (
            overlap(opts, guard_repo, git)
            if guard_repo
            else dispatch_worker.duplicate_error(opts, repo)
        )
        if error:
            return dispatch_offload.placement_result(repo, opts, error)
        return _launch_placed(
            opts, repo, place, herdr, (quota_runner, environ, herdr_runner)
        )


def _launch_placed(
    opts: DispatchOptions,
    repo: Path,
    place: Placement,
    herdr: Runner,
    extras: tuple[Runner | None, Mapping[str, str] | None, Runner],
) -> DispatchResult:
    from agent_ops import dispatch_worker

    quota_runner, environ, local_herdr = extras
    known = divisions.load_divisions()
    owner = divisions_match.resolve_division(repo, known)
    env = os.environ if environ is None else environ
    div = (
        known.get(opts.division) or divisions.Division(opts.division)
        if opts.division
        else dispatch_worker.dispatch_division(opts, owner, local_herdr, env)
    )
    release = dispatch_release.grants_for(opts.mode, repo, opts.release)
    sidecar = sidecars.resolve_sidecar(repo)
    pick = "build" if release else opts.mode
    chosen, extra, fallback = dispatch_worker.worker_host(
        opts,
        quota_select.SelectContext(
            pick,
            pick,
            opts.kind,
            not opts.kind,
            environ=env,
            herdr=local_herdr,
            quota_runner=quota_runner,
            strength=opts.strength,
            effort=opts.effort,
        ),
    )
    name = dispatch_worker.worker_name(repo.name, opts.mode, opts.name)
    dispatch_id = divisions.make_id("d", time.time())
    place, herdr, wt, cwd, fallback_note = dispatch_offload.prepare_launch_target(
        place, (herdr, local_herdr), repo, (dispatch_id, opts.mode), (div.name, name)
    )
    if opts.hold_reason and not (
        wt or (place.remote and opts.mode in {"build", "release"})
    ):
        return dispatch_offload.placement_result(
            repo, opts, "--hold requires a dispatch worktree"
        )
    estimate = offload.estimate_workload(repo, opts.mode, opts.workload, gpu=opts.gpu)
    machine = dispatch_offload.summary_machine(place)
    int_spec = (
        interactive.InteractiveSpec(
            cwd,
            div.name,
            div.tag,
            opts.mode,
            dispatch_id,
            opts.name or repo.name,
            sidecar.dir if sidecar else None,
            workspace_prefix=div.workspace_prefix,
            workspace=opts.workspace,
            extra_env=opts.extra_env,
        )
        if opts.interactive
        else None
    )
    ctx = dispatch_context.DispatchContext(
        repo,
        div,
        opts.mode,
        dispatch_id,
        sidecar,
        int_spec,
        wt,
        release,
        name=opts.name,
        task=opts.task,
        launch_cwd=str(cwd) if place.remote else "",
        estimate=estimate.as_dict(),
        machine=machine,
        keep_local_reason=place.keep_local_reason,
        offload_host=place.host if place.remote else None,
        supersedes=opts.supersedes,
    )
    dispatch_context.record_launch(ctx, "", "", "", None)
    ws_id, pane, open_err = dispatch_context.open_pane(herdr, ctx)
    notes = (
        worker_models.explicit_kind_override_note(opts.kind),
        fallback_note,
        place.keep_local_note(),
        estimate.summary(machine),
    )
    result = dispatch_worker.DispatchResult(
        name,
        repo,
        div.name,
        ws_id,
        pane,
        opts.mode,
        chosen,
        policy_note="\n".join(filter(None, notes)),
        machine=machine,
    )
    if open_err:
        dispatch_context.record_launch(ctx, "", "failed", "", None)
        return replace(result, error=open_err)
    start: _Start = (extra, fallback, cwd, env, pick, int_spec)
    return _start_worker(opts, ctx, herdr, result, start)


def _start_worker(
    opts: DispatchOptions,
    ctx: dispatch_context.DispatchContext,
    herdr: Runner,
    result: DispatchResult,
    start: _Start,
) -> DispatchResult:
    try:
        if opts.hold_reason:
            hold = merge_holds.new_hold(ctx.dispatch_id, opts.hold_reason, "lead")
            receipt = merge_holds.add_hold(hold).describe()
            result = replace(result, policy_note=f"{receipt}\n{result.policy_note}")
        started = dispatch_offload.start_and_brief(opts, ctx, herdr, result, start)
    except (OSError, merge_holds.HoldStoreError) as exc:
        pre_prompt = isinstance(exc, dispatch_context.SupersessionError)
        pane = exc.pane if pre_prompt else result.pane
        herdr_launch.close_superseded_panes(herdr, [pane])
        error = f"{ctx.dispatch_id}: {exc}"
        started = replace(
            result, dispatch_id="" if pre_prompt else ctx.dispatch_id, error=error
        )
    if all((started.error, not started.dispatch_id)):
        dispatch_context.record_launch(ctx, "", "failed", "", None)
    return started
