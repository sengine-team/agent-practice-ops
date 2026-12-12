"""Leftover merged dispatch branches and shared remote workspace SSH."""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import CommandResult, Runner
    from agent_ops.offload_host import OffloadHost


def leftover_branches(
    host: OffloadHost, ssh: Runner | None, dry_run: bool
) -> tuple[str, ...]:
    """Delete merged ``dispatch/*`` branches whose worktree is already gone."""
    target = integration_branch(host, ssh)
    if not target:
        return ()
    repo = shlex.quote(host.repo_root)
    cmd = f"git -C {repo} branch --list 'dispatch/*' --format='%(refname:short)'"
    listed = ssh_run(host, ssh, cmd)
    if listed.returncode != 0:
        err = f"could not list dispatch branches for {host.name!r}"
        raise ValueError(_why(listed.stderr, err))
    removed: list[str] = []
    for raw in listed.stdout.splitlines():
        branch = raw.strip()
        if branch and _take_leftover(host, ssh, (repo, target, branch, dry_run)):
            removed.append(branch)
    return tuple(removed)


def _take_leftover(
    host: OffloadHost, ssh: Runner | None, spec: tuple[str, str, str, bool]
) -> bool:
    repo, target, branch, dry_run = spec
    ident = branch.removeprefix("dispatch/")
    path = f"{host.workspace_root.rstrip('/')}/dispatch-{ident}"
    if not _workspace_absent(host, ssh, path):
        return False
    if not _branch_merged(host, ssh, (repo, branch, target)):
        return False
    if dry_run:
        return True
    done = ssh_run(host, ssh, f"git -C {repo} branch -D {shlex.quote(branch)}")
    if done.returncode != 0:
        raise ValueError(
            _why(done.stderr, f"could not delete leftover branch {branch}")
        )
    return True


def _workspace_absent(host: OffloadHost, ssh: Runner | None, path: str) -> bool:
    present = ssh_run(host, ssh, f"test -d {shlex.quote(path)}")
    if present.returncode == 0:
        return False
    if present.returncode != 1:
        raise ValueError(_why(present.stderr, f"could not check workspace {path}"))
    return True


def _branch_merged(
    host: OffloadHost, ssh: Runner | None, spec: tuple[str, str, str]
) -> bool:
    repo, branch, target = spec
    merged = ssh_run(
        host,
        ssh,
        f"git -C {repo} merge-base --is-ancestor {shlex.quote(branch)} "
        f"{shlex.quote(target)}",
    )
    if merged.returncode not in {0, 1}:
        raise ValueError(_why(merged.stderr, f"could not check merge of {branch}"))
    return merged.returncode == 0


def integration_branch(host: OffloadHost, ssh: Runner | None) -> str:
    """Return ``main`` or ``master`` when that ref exists on the remote repo."""
    repo = shlex.quote(host.repo_root)
    for name in ("main", "master"):
        found = ssh_run(host, ssh, f"git -C {repo} rev-parse --verify -q {name}")
        if found.returncode == 0:
            return name
        if found.returncode != 1:
            err = f"could not read integration branch on {host.name!r}"
            raise ValueError(_why(found.stderr, err))
    return ""


def ssh_run(host: OffloadHost, ssh: Runner | None, command: str) -> CommandResult:
    """Run one remote command on ``host.ssh_host``."""
    runner = make_runner("ssh", seconds=120.0) if ssh is None else ssh
    args: Sequence[str] = (
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=5",
        host.ssh_host,
        command,
    )
    return runner(args)


def _why(stderr: str, fallback: str) -> str:
    return stderr.strip() or fallback
