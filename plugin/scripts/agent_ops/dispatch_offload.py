"""Dispatch flags and launch placement for portable offload hosts."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_scope,
    dispatch_worktree,
    offload,
    offload_guard,
    offload_local,
    offload_policy,
    plugin_scope,
)
from agent_ops.commands import make_runner
from agent_ops.offload_parse import resolve_named_host

if TYPE_CHECKING:
    import argparse

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult


def add_offload_flags(cmd: argparse.ArgumentParser) -> None:
    """Register ``--machine`` and ``--workload`` on ``agent-ops dispatch``."""
    _ = cmd.add_argument(
        "--machine",
        default="",
        help="offload host name or SSH alias, auto, offload (auto without this machine), or "
        "local; omit to use default_machine",
    )
    _ = cmd.add_argument(
        "--workload",
        default="",
        help="workload class; defaults from --mode",
    )
    _ = cmd.add_argument(
        "--gpu",
        action="store_true",
        help="mark the dispatch as needing a GPU host (6 GiB unless --gpu-gib)",
    )
    _ = cmd.add_argument("--gpu-gib", type=float, help="GPU GiB the dispatch needs")
    _ = cmd.add_argument(
        "--dry-run",
        action="store_true",
        help="print the workload estimate and chosen machine without launching",
    )
    plugin_scope.add_profile_flag(cmd)


def place_launch(
    machine: str,
    workload: str,
    mode: str,
    target: tuple[Path, float],
    runner: Runner,
) -> tuple[offload.Placement, Runner, str]:
    """Resolve offload placement and the Herdr runner for one dispatch."""
    repo, gpu = target
    place = offload.placement(machine, workload, mode, (repo, True, gpu), True)
    if place.error:
        return place, runner, place.error
    return place, place.bind(runner), ""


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


type LaunchIds = tuple[str, str] | tuple[str, str, str]


def placed_cwd(
    place: offload.Placement,
    worktree: dispatch_worktree.DispatchWorktree | None,
    repo: Path,
    ids: LaunchIds,
) -> Path:
    """Return the launch cwd, creating a remote workspace when configured."""
    dispatch_id, mode = ids[0], ids[1]
    base_commit = ids[2] if len(ids) == 3 else ""
    cwd = launch_cwd(place, worktree, repo)
    host = place.host
    if not (place.remote and host is not None):
        return cwd
    if why := offload_guard.master_error(host.name, host.ssh_host):
        raise ValueError(why)
    root = host.workspace_root
    if not root and mode not in {"build", "release"}:
        if host.sync_on_dispatch or host.keep_warm_repos:
            warm = _prepare_remote_repo(host, repo)
            placed = replace(host, repo_root=warm)
            offload_local.sync_landed(placed, repo, base_commit or "HEAD")
            offload.require_hook(placed, warm)
            return Path(warm)
        return cwd
    commit = base_commit or _dispatch_head(repo)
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
    offload_local.sync_landed(placed, repo, commit)
    path = offload.prepare_workspace(placed, dispatch_id, commit, local_repo=repo)
    offload.require_hook(placed, path)
    return Path(path)


LaunchRefusedError = offload.LaunchRefusedError


def _dispatch_head(repo: Path) -> str:
    head = make_runner("git")(["-C", str(repo), "rev-parse", "HEAD"])
    if head.returncode != 0 or not (commit := head.stdout.strip()):
        raise ValueError("could not read dispatch HEAD")
    return commit


def prepare_launch_target(
    place: offload.Placement,
    runners: tuple[Runner, Runner],
    repo: Path,
    ids: LaunchIds,
    label: tuple[str, str],
) -> tuple[
    offload.Placement,
    Runner,
    dispatch_worktree.DispatchWorktree | None,
    Path,
    str,
    str,
]:
    """Prepare the launch worktree and cwd, falling back to local on remote failure.

    The last item is the commit a remote build or release workspace starts from,
    so the return can tell an unadvanced branch from merged work.
    """
    herdr, local_herdr = runners
    dispatch_id, mode = ids[0], ids[1]
    fallback_note = ""
    if place.remote:
        try:
            base = ids[2] if len(ids) == 3 else ""
            if mode in {"build", "release"}:
                base = base or _dispatch_head(repo)
            cwd = placed_cwd(place, None, repo, (dispatch_id, mode, base))
            return place, herdr, None, cwd, "", base
        except ValueError as exc:
            host_name = place.host.name if place.host is not None else "remote"
            fallback_note = f"offload fallback to local ({host_name}: {exc})"
            place = offload.Placement(None, "", "", False)
            herdr = local_herdr
    base_commit = ids[2] if len(ids) == 3 else ""
    wt = dispatch_worktree.for_mode(mode, (repo, base_commit), dispatch_id, *label)
    return place, herdr, wt, launch_cwd(place, wt, repo), fallback_note, ""


def _prepare_remote_repo(host: offload.OffloadHost, repo: Path) -> str:
    return offload.prepare_warm(
        host,
        repo_name=offload_local.repo_name(repo),
        clone_url=offload_local.clone_url(repo),
    )


def launch_machine(
    machine: str, interactive: bool, job: offload_guard.Job = ("", "", None)
) -> tuple[str, str]:
    """Return the machine and keep-local reason, or refuse an invalid named host."""
    named = machine not in {"", "local", *offload_policy.AUTO_MACHINES}
    if named:
        _ = resolve_named_host(machine, offload.load_hosts())
    chosen = machine or offload_policy.default_machine(offload.host_file())
    if why := offload_guard.local_reason(chosen, job):
        if named:
            raise ValueError(f"cannot dispatch to {machine!r}: {why}")
        return "local", why
    if interactive and chosen == "auto":
        return "local", ""
    return chosen, ""


def summary_machine(place: offload.Placement) -> str:
    """Name the placed host, or ``none`` when placement failed with no host."""
    if place.host is not None:
        return place.host.name
    return "none" if place.error else "local"


def waiting_suffix(note: str) -> str:
    """Keep the local inbox sentence unless the summary names a remote host."""
    _, separator, machine = note.rpartition("machine=")
    if separator and machine not in {"", "local"}:
        return ""
    return ". The brief is queued in the worker's dispatch inbox"


def dry_run_result(
    chosen: tuple[str, str], opts: DispatchOptions, repo: Path
) -> tuple[str, str]:
    """Return ``(summary, error)`` for a dry-run of ``launch_machine``'s ``chosen``."""
    machine, why = chosen
    estimate = offload.estimate_workload(repo, opts.mode, opts.workload, gpu=opts.gpu)
    place = offload.placement(
        machine, opts.workload, opts.mode, (repo, True, opts.gpu), persist=False
    )
    summary = estimate.summary(summary_machine(place))
    if why:
        summary = f"{summary}\nkept local: {why}"
    if opts.interactive and place.remote:
        return summary, "interactive dispatch cannot launch on a remote offload host"
    if opts.hold_reason and opts.mode == "release" and not place.remote:
        return summary, place.error or "--hold requires a dispatch worktree"
    return summary, place.error


def placement_result(
    repo: Path, opts: DispatchOptions, error: str, summary: str = ""
) -> DispatchResult:
    """Report placement when no worker was launched."""
    from agent_ops.dispatch_worker import DispatchResult

    return replace(
        DispatchResult("", repo, "", "", "", opts.mode, ""),
        brief=summary,
        error=error,
        policy_note=summary,
        dry_run=opts.dry_run and not error,
    )


start_and_brief = dispatch_scope.start_and_brief
