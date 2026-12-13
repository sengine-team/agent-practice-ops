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

if TYPE_CHECKING:
    import argparse

    from agent_ops.commands import Runner


def add_offload_flags(cmd: argparse.ArgumentParser) -> None:
    """Register ``--machine`` and ``--workload`` on ``agent-ops dispatch``."""
    _ = cmd.add_argument(
        "--machine",
        default="",
        help="offload host name, auto, offload (auto without this machine), or "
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
    alias = offload_guard.return_alias(host.name, offload.host_file())
    if why := offload_guard.back_channel_error(host.name, host.ssh_host, alias):
        raise ValueError(why)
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


def launch_machine(
    machine: str, interactive: bool, job: tuple[str, str] = ("", "")
) -> str:
    """Keep interactive auto placement and main-only ``(task, mode)`` jobs here."""
    chosen = machine or offload_policy.default_machine(offload.host_file())
    if interactive and chosen == "auto":
        return "local"
    return offload_guard.keep_local(chosen, *job)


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
    flags: tuple[float, bool],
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


def launch_note(note: str, repo: Path, mode: str, extra: tuple[str, float, str]) -> str:
    """Append the workload estimate to the dispatch policy note."""
    workload, gpu, machine = extra
    summary = offload.estimate_workload(repo, mode, workload, gpu=gpu).summary(machine)
    return f"{note}\n{summary}" if note else summary


start_and_brief = dispatch_scope.start_and_brief
