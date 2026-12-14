"""Launch one dispatched worker after offload placement succeeds."""

from __future__ import annotations

import os
import time
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_context,
    dispatch_offload,
    dispatch_release,
    divisions,
    divisions_match,
    herdr_launch,
    interactive,
    merge_holds,
    offload,
    quota_select,
    sidecars,
    worker_models,
)

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchMode, DispatchOptions, DispatchResult
    from agent_ops.offload import Placement
    from agent_ops.sidecars import Sidecar

_Start = tuple[
    tuple[str, ...],
    bool,
    Path,
    Mapping[str, str],
    str,
    interactive.InteractiveSpec | None,
]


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
        summary, error = dispatch_offload.dry_run_result(
            chosen, opts.workload, opts.mode, repo, (opts.gpu, opts.interactive)
        )
        return _fail(repo, opts.mode, error, summary, dry_run=not error)
    herdr_runner = dispatch_worker.make_runner("herdr") if runner is None else runner
    place, herdr, place_err = dispatch_offload.place_launch(
        chosen[0], opts.workload, opts.mode, (repo, opts.gpu), herdr_runner
    )
    chosen = dispatch_offload.summary_machine(place)
    summary = offload.estimate_workload(
        repo, opts.mode, opts.workload, gpu=opts.gpu
    ).summary(chosen)
    if place_err:
        return _fail(repo, opts.mode, place_err, summary)
    if opts.interactive and place.remote:
        return _fail(
            repo,
            opts.mode,
            "interactive dispatch cannot launch on a remote offload host",
            summary,
        )
    return _launch_placed(
        opts, repo, place, herdr, (quota_runner, environ, herdr_runner)
    )


def _fail(
    repo: Path,
    mode: DispatchMode,
    error: str,
    summary: str = "",
    *,
    dry_run: bool = False,
) -> DispatchResult:
    from agent_ops import dispatch_worker

    return dispatch_worker.DispatchResult(
        "",
        repo,
        "",
        "",
        "",
        mode,
        "",
        brief=summary,
        error=error,
        policy_note=summary,
        dry_run=dry_run,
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
    returns_branch = wt is not None or (
        place.remote and opts.mode in {"build", "release"}
    )
    if opts.hold_reason and not returns_branch:
        return _fail(repo, opts.mode, "--hold requires a dispatch worktree")
    estimate = offload.estimate_workload(repo, opts.mode, opts.workload, gpu=opts.gpu)
    machine = dispatch_offload.summary_machine(place)
    int_spec = _interactive_spec(opts, cwd, div, (dispatch_id, repo), sidecar)
    ctx = replace(
        dispatch_context.DispatchContext(
            repo, div, opts.mode, dispatch_id, sidecar, int_spec, wt, release
        ),
        name=opts.name,
        task=opts.task,
        launch_cwd=str(cwd) if place.remote else "",
        estimate=estimate.as_dict(),
        machine=machine,
        offload_host=place.host if place.remote else None,
    )
    ws_id, pane, open_err = dispatch_context.open_pane(herdr, ctx)
    override_note = worker_models.explicit_kind_override_note(opts.kind)
    prefix = (
        f"{override_note}\n{fallback_note}"
        if override_note and fallback_note
        else (override_note or fallback_note)
    )
    note = dispatch_offload.launch_note(
        prefix,
        repo,
        opts.mode,
        (opts.workload, opts.gpu, machine),
    )
    result = dispatch_worker.DispatchResult(
        name,
        repo,
        div.name,
        ws_id,
        pane,
        opts.mode,
        chosen,
        policy_note=note,
        machine=machine,
    )
    if open_err:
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
    if opts.hold_reason:
        try:
            hold = merge_holds.new_hold(ctx.dispatch_id, opts.hold_reason, "lead")
            receipt = merge_holds.add_hold(hold).describe()
        except (OSError, merge_holds.HoldStoreError) as exc:
            herdr_launch.close_superseded_panes(herdr, [result.pane])
            return replace(result, error=f"Could not store dispatch merge hold: {exc}")
        result = replace(result, policy_note=f"{receipt}\n{result.policy_note}")
    return dispatch_offload.start_and_brief(opts, ctx, herdr, result, start)


def _interactive_spec(
    opts: DispatchOptions,
    cwd: Path,
    div: divisions.Division,
    ids: tuple[str, Path],
    sidecar: Sidecar | None,
) -> interactive.InteractiveSpec | None:
    if not opts.interactive:
        return None
    dispatch_id, repo = ids
    return interactive.InteractiveSpec(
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
