"""Launch one dispatched worker after offload placement succeeds."""

from __future__ import annotations

import os
import time
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace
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
    quota_select,
    sidecars,
    worker_models,
)
from agent_ops.commands import make_runner as make_runner
from agent_ops.dispatch_overlap import overlap as overlap
from agent_ops.dispatch_overlap import repo_root as repo_root

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult
    from agent_ops.offload import Placement

from agent_ops.dispatch_herdr_inventory import live_agents as live_agents

_Start = tuple[
    tuple[str, ...],
    bool,
    Path,
    Mapping[str, str],
    str,
    interactive.InteractiveSpec | None,
]


@dataclass(frozen=True)
class _LaunchPlacement:
    place: Placement
    herdr: Runner
    quota_runner: Runner | None
    environ: Mapping[str, str]
    local_herdr: Runner
    division: divisions.Division
    stale: tuple[str, ...]
    admission: ExitStack


@dataclass(frozen=True)
class _InteractiveInputs:
    cwd: Path
    division: divisions.Division
    dispatch_id: str
    sidecar: sidecars.Sidecar | None
    repo_name: str


_GUARDED = {"build", "garden"}


def _check_overlap(
    opts: DispatchOptions,
    repo: Path,
    git: Runner,
    herdr: Runner | None,
    stale: list[str],
) -> str:
    from agent_ops import dispatch_worker

    if opts.mode in _GUARDED:
        return overlap(opts, repo_root(repo, git), git, herdr, stale)
    return dispatch_worker.duplicate_error(opts, repo)


def run(
    opts: DispatchOptions,
    repo: Path,
    *,
    runner: Runner | None = None,
    quota_runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
) -> DispatchResult:
    """Spawn one scoped worker into ``<short>:ao`` and send its brief."""
    from agent_ops import dispatch_worker

    if merge_holds.fenced(opts.reserved_dispatch):
        return dispatch_offload.placement_result(
            repo, opts, "dispatch permanently retired"
        )
    known = divisions.load_divisions()
    owner = divisions_match.resolve_division(repo, known, inherit_checkout=True)
    env = os.environ if environ is None else environ
    div = (
        known.get(opts.division, divisions.Division(opts.division))
        if opts.division
        else dispatch_worker.dispatch_division(opts, owner, runner, env)
    )
    if opts.division == "oversee":
        from agent_ops import dispatch_oversee

        dispatch_oversee.validate_routed(opts, owner)
    job = (opts.task, opts.mode, repo)
    chosen = dispatch_offload.launch_machine(opts.machine, opts.interactive, job)
    git = make_runner("git")
    stale: list[str] = []
    if opts.dry_run:
        if refusal := _check_overlap(opts, repo, git, runner, stale):
            return dispatch_offload.placement_result(repo, opts, refusal)
        summary, error = dispatch_offload.dry_run_result(chosen, opts, repo)
        note = "\n".join(filter(None, (*stale, summary)))
        return dispatch_offload.placement_result(repo, opts, error, note)
    # Read what the launch writes before anything is spawned.
    dispatch_worktree.require_launch_state(div.name)
    herdr_runner = dispatch_worker.make_runner("herdr") if runner is None else runner
    place, herdr, place_err = dispatch_offload.place_launch(
        chosen[0], opts.workload, opts.mode, (repo, opts.gpu), herdr_runner
    )
    if opts.interactive and place.remote:
        place_err = (
            place_err or "interactive dispatch cannot launch on a remote offload host"
        )
    if place_err:
        est = offload.estimate_workload(repo, opts.mode, opts.workload, gpu=opts.gpu)
        summary = est.summary(dispatch_offload.summary_machine(place))
        return dispatch_offload.placement_result(repo, opts, place_err, summary)
    place = replace(place, keep_local_reason=chosen[1])
    root = repo_root(repo, git)
    # Launchers share the landing barrier. Replacements need it exclusively
    # until their supersession holds are durable.
    with (
        dispatch_worktree.dispatch_lock(root, shared=not opts.supersedes),
        ExitStack() as admission,
    ):
        if opts.mode in _GUARDED:
            _ = admission.enter_context(
                dispatch_worktree.dispatch_lock(root, admission=True)
            )
        if error := _check_overlap(opts, repo, git, herdr_runner, stale):
            return dispatch_offload.placement_result(repo, opts, error)
        launch = _LaunchPlacement(
            place,
            herdr,
            quota_runner,
            env,
            herdr_runner,
            div,
            tuple(stale),
            admission,
        )
        return _launch_placed(opts, repo, launch)


def _interactive_spec(
    opts: DispatchOptions,
    inputs: _InteractiveInputs,
) -> interactive.InteractiveSpec | None:
    if not opts.interactive:
        return None
    return interactive.InteractiveSpec(
        inputs.cwd,
        inputs.division.name,
        inputs.division.tag,
        opts.mode,
        inputs.dispatch_id,
        opts.name or inputs.repo_name,
        inputs.sidecar.dir if inputs.sidecar else None,
        workspace_prefix=inputs.division.workspace_prefix,
        workspace=opts.workspace,
        extra_env=opts.extra_env,
    )


def _record_context(ctx: dispatch_context.DispatchContext) -> str | None:
    try:
        dispatch_context.record_launch(ctx, "", "", "", None)
    except dispatch_context.SupersessionError as exc:
        error = f"{ctx.dispatch_id}: {exc}"
        try:
            dispatch_context.record_launch(ctx, "", "failed", "", None)
        except dispatch_context.SupersessionError as failed:
            error += f"; could not record failed launch: {failed}"
        return error
    return None


def _launch_placed(
    opts: DispatchOptions,
    repo: Path,
    launch: _LaunchPlacement,
) -> DispatchResult:
    from agent_ops import dispatch_worker

    place, herdr = launch.place, launch.herdr
    quota_runner, env, local_herdr = (
        launch.quota_runner,
        launch.environ,
        launch.local_herdr,
    )
    div, stale = launch.division, launch.stale
    release = dispatch_release.grants_for(opts.mode, repo, opts.release)
    sidecar = sidecars.resolve_sidecar(repo)
    pick = "build" if release else opts.mode
    sel = quota_select.SelectContext(
        pick,
        pick,
        opts.kind,
        not opts.kind,
        environ=env,
        herdr=local_herdr,
        quota_runner=quota_runner,
        strength=opts.strength,
        effort=opts.effort,
    )
    chosen, extra, fallback = dispatch_worker.worker_host(opts, sel)
    name = dispatch_worker.worker_name(repo.name, opts.mode, opts.name)
    did = opts.reserved_dispatch or divisions.make_id("d", time.time())
    if merge_holds.fenced(did):
        return dispatch_offload.placement_result(
            repo, opts, "dispatch permanently retired"
        )
    try:
        target = dispatch_offload.prepare_launch_target(
            place,
            (herdr, local_herdr),
            repo,
            (did, opts.mode, opts.design_base),
            (div.name, name),
        )
    except dispatch_offload.LaunchRefusedError as exc:
        return dispatch_offload.placement_result(repo, opts, str(exc))
    place, herdr, wt, cwd, fb_note, base = target
    wt = dispatch_worktree.record_goal(
        wt,
        opts.task,
        scope=opts.scope,
        design=opts.design,
        plan_links=dispatch_worktree.plan_link_pairs(opts.plan, opts.unit),
        write_paths=opts.write_paths,
    )
    remote_wt = place.remote and opts.mode in {"build", "release"}
    if opts.hold_reason and not (wt or remote_wt):
        return dispatch_offload.placement_result(
            repo, opts, "--hold requires a dispatch worktree"
        )
    est = offload.estimate_workload(repo, opts.mode, opts.workload, gpu=opts.gpu)
    machine = dispatch_offload.summary_machine(place)
    spec = _interactive_spec(
        opts, _InteractiveInputs(cwd, div, did, sidecar, repo.name)
    )
    lcwd = str(cwd) if place.remote else ""
    ohost = place.host if place.remote else None
    ctx = dispatch_context.DispatchContext(
        repo,
        div,
        opts.mode,
        did,
        sidecar,
        spec,
        wt,
        release,
        opts.name,
        opts.task,
        lcwd,
        est.as_dict(),
        machine,
        ohost,
        place.keep_local_reason,
        opts.supersedes,
        priority=opts.priority,
        design=opts.design,
        scope=opts.scope,
        base_commit=base,
        write_paths=opts.write_paths,
        plan_units=dispatch_worktree.plan_link_pairs(opts.plan, opts.unit),
    )
    if error := _record_context(ctx):
        return dispatch_offload.placement_result(repo, opts, error)
    launch.admission.close()
    try:
        ws_id, pane, open_err = dispatch_context.open_pane(herdr, ctx)
    except OSError:
        dispatch_context.record_launch(ctx, "", "failed", "", None)
        raise
    notes = (
        *stale,
        worker_models.explicit_kind_override_note(opts.kind),
        fb_note,
        place.keep_local_note(),
        est.summary(machine),
    )
    note_str = "\n".join(filter(None, notes))
    result = dispatch_worker.DispatchResult(
        name,
        repo,
        div.name,
        ws_id,
        pane,
        opts.mode,
        chosen,
        policy_note=note_str,
        machine=machine,
    )
    if open_err:
        dispatch_context.record_launch(ctx, "", "failed", "", None)
        return replace(result, error=open_err)
    return _start_worker(
        opts, ctx, herdr, result, (extra, fallback, cwd, env, pick, spec)
    )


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
    except (OSError, merge_holds.HoldStoreError, divisions.StateReadError) as exc:
        pre_prompt = isinstance(exc, dispatch_context.SupersessionError)
        pane = exc.pane if pre_prompt else result.pane
        herdr_launch.close_superseded_panes(herdr, [pane])
        error = f"{ctx.dispatch_id}: {exc}"
        if isinstance(exc, divisions.StateReadError):
            dispatch_worktree.report_unreadable(exc)
        started = replace(
            result, dispatch_id="" if pre_prompt else ctx.dispatch_id, error=error
        )
    if all((started.error, not started.dispatch_id)):
        dispatch_context.record_launch(ctx, "", "failed", "", None)
    return started
