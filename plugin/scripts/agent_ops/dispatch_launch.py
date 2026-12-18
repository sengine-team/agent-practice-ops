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
    quota_select,
    sidecars,
    worker_models,
)
from agent_ops.commands import make_runner as make_runner
from agent_ops.dispatch_overlap import overlap as overlap
from agent_ops.dispatch_overlap import repo_root as repo_root
from agent_ops.jsontypes import JsonObject, is_list, loads_object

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


def _herdr_argv(machine: str) -> list[str]:
    if machine == "local":
        return ["agent", "list"]
    for host in offload.load_hosts():
        if host.herdr_machine and machine in {host.name, host.herdr_machine}:
            return ["--machine", host.herdr_machine, "agent", "list"]
    return []


def live_agents(
    machine: str, herdr: Runner, cache: dict[str, set[str] | None]
) -> set[str] | None:
    """Return live Herdr agent names on ``machine``, or None if unreachable."""
    if machine in cache:
        return cache[machine]
    argv = _herdr_argv(machine)
    res = herdr(argv) if argv else None
    parsed = loads_object(res.stdout) if res and res.returncode == 0 else None
    result = parsed.get("result") if parsed else None
    rows = result.get("agents") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        cache[machine] = None
        return None
    names = {
        n
        for r in rows
        if isinstance(r, JsonObject) and isinstance(n := r.get("name"), str)
    }
    cache[machine] = names
    return names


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
    guard_repo = repo_root(repo, git) if opts.mode in _GUARDED else None
    lock = dispatch_worktree.dispatch_lock(guard_repo) if guard_repo else nullcontext()
    with lock:
        if error := _check_overlap(opts, repo, git, herdr_runner, stale):
            return dispatch_offload.placement_result(repo, opts, error)
        extras = (quota_runner, environ, herdr_runner, tuple(stale))
        return _launch_placed(opts, repo, place, herdr, extras)


def _launch_placed(
    opts: DispatchOptions,
    repo: Path,
    place: Placement,
    herdr: Runner,
    extras: tuple[Runner | None, Mapping[str, str] | None, Runner, tuple[str, ...]],
) -> DispatchResult:
    from agent_ops import dispatch_worker

    quota_runner, environ, local_herdr, stale = extras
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
    did = divisions.make_id("d", time.time())
    place, herdr, wt, cwd, fb_note = dispatch_offload.prepare_launch_target(
        place,
        (herdr, local_herdr),
        repo,
        (did, opts.mode, opts.design_base),
        (div.name, name),
    )
    wt = dispatch_worktree.record_goal(wt, opts.task)
    remote_wt = place.remote and opts.mode in {"build", "release"}
    if opts.hold_reason and not (wt or remote_wt):
        return dispatch_offload.placement_result(
            repo, opts, "--hold requires a dispatch worktree"
        )
    est = offload.estimate_workload(repo, opts.mode, opts.workload, gpu=opts.gpu)
    machine, sdir = (
        dispatch_offload.summary_machine(place),
        sidecar.dir if sidecar else None,
    )
    spec = (
        interactive.InteractiveSpec(
            cwd,
            div.name,
            div.tag,
            opts.mode,
            did,
            opts.name or repo.name,
            sdir,
            workspace_prefix=div.workspace_prefix,
            workspace=opts.workspace,
            extra_env=opts.extra_env,
        )
        if opts.interactive
        else None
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
    )
    dispatch_context.record_launch(ctx, "", "", "", None)
    ws_id, pane, open_err = dispatch_context.open_pane(herdr, ctx)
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
