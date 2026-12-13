"""Dispatch flags and launch placement for portable offload hosts."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_context,
    dispatch_release,
    dispatch_worktree,
    herdr_launch,
    interactive,
    offload,
    offload_local,
    offload_policy,
    prompts,
)
from agent_ops.commands import make_runner
from agent_ops.herdr_verify import where

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult


def add_offload_flags(cmd: argparse.ArgumentParser) -> None:
    """Register ``--machine`` and ``--workload`` on ``agent-ops dispatch``."""
    _ = cmd.add_argument(
        "--machine",
        default="",
        help="offload host name, auto, or local; omit to use default_machine",
    )
    _ = cmd.add_argument(
        "--workload",
        default="",
        help="workload class; defaults from --mode",
    )
    _ = cmd.add_argument(
        "--gpu",
        action="store_true",
        help="mark the dispatch as needing a GPU host",
    )
    _ = cmd.add_argument(
        "--dry-run",
        action="store_true",
        help="print the workload estimate and chosen machine without launching",
    )


def place_launch(
    machine: str,
    workload: str,
    mode: str,
    target: tuple[Path, bool],
    runner: Runner,
) -> tuple[offload.Placement, Runner, str]:
    """Resolve offload placement and the Herdr runner for one dispatch."""
    repo, gpu = target
    place = offload.placement(machine, workload, mode, (repo, True, gpu), True)
    if place.error:
        return place, runner, place.error
    return place, place.bind(runner), ""


def local_worktree(
    remote: bool,
    mode: str,
    repo: Path,
    dispatch_id: str,
    label: tuple[str, str],
) -> dispatch_worktree.DispatchWorktree | None:
    """Create a local worktree unless the launch is remote."""
    if remote:
        return None
    division, name = label
    return dispatch_worktree.for_mode(mode, repo, dispatch_id, division, name)


def launch_cwd(
    place: offload.Placement,
    worktree: dispatch_worktree.DispatchWorktree | None,
    repo: Path,
) -> Path:
    """Pick the worker cwd for a local or remote launch."""
    if place.remote and place.cwd:
        return Path(place.cwd)
    if worktree is not None:
        return Path(worktree.worktree)
    return repo


def placed_cwd(
    place: offload.Placement,
    worktree: dispatch_worktree.DispatchWorktree | None,
    repo: Path,
    ids: tuple[str, str],
) -> Path:
    """Return the launch cwd, creating a remote workspace when configured."""
    dispatch_id, mode = ids
    cwd = launch_cwd(place, worktree, repo)
    host = place.host
    if not (place.remote and host is not None):
        return cwd
    root = host.workspace_root
    if not root and mode not in {"build", "release"}:
        if host.sync_on_dispatch or host.keep_warm_repos:
            return Path(_prepare_remote_repo(host, repo))
        return cwd
    head = make_runner("git")(["-C", str(repo), "rev-parse", "HEAD"])
    commit = head.stdout.strip()
    if head.returncode != 0 or not commit:
        raise ValueError("could not read dispatch HEAD")
    remote_repo = _prepare_remote_repo(host, repo)
    if not root and mode in {"build", "release"}:
        root = f"{remote_repo.rstrip('/')}/.worktrees"
    placed = replace(
        host,
        repo_root=remote_repo,
        workspace_root=root,
        keep_warm_repos=False,
        sync_on_dispatch=False,
    )
    return Path(offload.prepare_workspace(placed, dispatch_id, commit, local_repo=repo))


def prepare_launch_target(
    place: offload.Placement,
    runners: tuple[Runner, Runner],
    repo: Path,
    ids: tuple[str, str],
    label: tuple[str, str],
) -> tuple[
    offload.Placement,
    Runner,
    dispatch_worktree.DispatchWorktree | None,
    Path,
    str,
]:
    """Prepare the launch worktree and cwd, falling back to local on remote failure."""
    herdr, local_herdr = runners
    dispatch_id, mode = ids
    fallback_note = ""
    if place.remote:
        try:
            cwd = placed_cwd(place, None, repo, ids)
            return place, herdr, None, cwd, ""
        except ValueError as exc:
            host_name = place.host.name if place.host is not None else "remote"
            fallback_note = f"offload fallback to local ({host_name}: {exc})"
            place = offload.Placement(None, "", "", False)
            herdr = local_herdr
    wt = local_worktree(False, mode, repo, dispatch_id, label)
    return place, herdr, wt, launch_cwd(place, wt, repo), fallback_note


def _prepare_remote_repo(host: offload.OffloadHost, repo: Path) -> str:
    return offload.prepare_warm(
        host,
        repo_name=offload_local.repo_name(repo),
        clone_url=offload_local.clone_url(repo),
    )


def launch_machine(machine: str, interactive: bool) -> str:
    """Keep interactive auto placement on this machine."""
    chosen = machine or offload_policy.default_machine(offload.host_file())
    if interactive and chosen == "auto":
        return "local"
    return chosen


def summary_machine(place: offload.Placement) -> str:
    """Name the placed host, or ``none`` when placement failed with no host."""
    if place.host is not None:
        return place.host.name
    return "none" if place.error else "local"


def waiting_suffix(note: str) -> str:
    """Keep the local inbox sentence unless the summary names a remote host."""
    parts = note.rsplit("machine=", 1)
    machine = parts[1] if len(parts) == 2 else ""
    if machine not in {"", "local"}:
        return ""
    return ". The brief is queued in the worker's dispatch inbox"


def dry_run_result(
    opts_machine: str,
    workload: str,
    mode: str,
    repo: Path,
    flags: tuple[bool, bool],
) -> tuple[str, str]:
    """Return ``(summary, error)`` for a dispatch dry-run."""
    gpu, interactive = flags
    machine = launch_machine(opts_machine, interactive)
    estimate = offload.estimate_workload(repo, mode, workload, gpu=gpu)
    place = offload.placement(machine, workload, mode, (repo, True, gpu), persist=False)
    summary = estimate.summary(summary_machine(place))
    if interactive and place.remote:
        return summary, "interactive dispatch cannot launch on a remote offload host"
    return summary, place.error


def launch_note(note: str, repo: Path, mode: str, extra: tuple[str, bool, str]) -> str:
    """Append the workload estimate to the dispatch policy note."""
    workload, gpu, machine = extra
    summary = offload.estimate_workload(repo, mode, workload, gpu=gpu).summary(machine)
    return f"{note}\n{summary}" if note else summary


def start_and_brief(
    opts: DispatchOptions,
    ctx: dispatch_context.DispatchContext,
    herdr: Runner,
    result: DispatchResult,
    start: tuple[
        tuple[str, ...],
        bool,
        Path,
        Mapping[str, str],
        str,
        interactive.InteractiveSpec | None,
    ],
) -> DispatchResult:
    """Start the placed worker and send its brief."""
    from agent_ops import dispatch_worker

    extra, fallback, cwd, env, pick, int_spec = start
    perms = herdr_launch.as_perm_spec(
        opts.permissions, default_role=dispatch_release.perm_role(opts.mode)
    )
    l_opts = herdr_launch.LaunchOptions(
        result.agent,
        result.kind,
        result.pane,
        extra,
        True,
        True,
        perms,
        allow_host_fallback=fallback,
    )
    pre_trust = (
        offload_local.preapprove_remote_trust(ctx.offload_host, result.kind, cwd)
        if ctx.launch_cwd
        else dispatch_worktree.preapprove_folder_trust(result.kind, cwd, environ=env)
    )
    launched = dispatch_worker.start_agent_verified(
        herdr,
        l_opts,
        lambda _c: dispatch_context.open_pane(herdr, ctx),
        (pick, "", not ctx.launch_cwd),
    )
    who, chosen = launched.name or result.agent, launched.kind
    ws_id, pane = where(launched, result.workspace, result.pane)
    result = replace(result, agent=who, workspace=ws_id, pane=pane, kind=chosen)
    if launched.error:
        herdr_launch.close_superseded_panes(herdr, [pane])
        return replace(result, error=launched.error)
    dispatch_context.record_launch(ctx, who, chosen, pane, launched.model)
    body = dispatch_context.worker_brief(ctx, opts.task, chosen)
    brief = (
        body
        if ctx.launch_cwd
        else prompts.prompt_pointer(
            prompts.write_prompt(f"dispatch-{ctx.dispatch_id}", body)
        )
    )
    prompt_err = ""
    if not (ctx.launch_cwd and launched.waiting_on_prompt):
        prompt_err = (
            dispatch_worker.prompt_dispatch(herdr, who, brief, chosen)
            if ctx.launch_cwd
            else dispatch_worker.dispatch_brief(
                herdr, launched, who, brief, ctx.dispatch_id
            )
        )
    if int_spec is not None:
        _ = interactive.register_interactive(
            herdr, int_spec, (who, ws_id, pane), opts.task
        )
    trusted = (pre_trust and chosen == l_opts.kind) or launched.trust_approved
    return replace(
        result,
        waiting_on_prompt=launched.waiting_on_prompt and not prompt_err,
        trust_approved=trusted,
        brief=brief,
        error=prompt_err,
        fallback=launched.fallback,
        model=launched.model,
        dispatch_id=ctx.dispatch_id,
    )
