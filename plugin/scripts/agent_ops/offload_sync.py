"""Warm base clones: dispatch fetch and fast-forward sync."""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

from agent_ops.offload_cleanup import ssh_run

if TYPE_CHECKING:
    from agent_ops.commands import CommandResult, Runner
    from agent_ops.offload_host import OffloadHost


def prepare_warm(host: OffloadHost, ssh: Runner | None = None) -> None:
    """Require a warm clone and fetch it when dispatch sync is on."""
    if host.keep_warm_repos:
        _require_warm(host, ssh)
    if host.sync_on_dispatch:
        _git(host, ssh, "fetch --prune")


def sync_warm(host: OffloadHost, ssh: Runner | None = None) -> str:
    """Fast-forward a clean warm base clone to origin/master."""
    if not host.keep_warm_repos:
        raise ValueError(f"offload host {host.name!r} does not keep a warm clone")
    _require_warm(host, ssh)
    _require_clean_master(host, ssh)
    _git(host, ssh, "fetch --prune origin")
    _require_clean_master(host, ssh)
    _git(host, ssh, "merge --ff-only origin/master")
    return host.name


def _require_warm(host: OffloadHost, ssh: Runner | None) -> None:
    if not host.repo_root:
        raise ValueError(f"offload host {host.name!r} has no repo_root")
    repo = shlex.quote(host.repo_root)
    found = ssh_run(
        host,
        ssh,
        f'cd {repo} && test "$(pwd -P)" = "$(git rev-parse --show-toplevel)"',
    )
    if found.returncode != 0:
        raise ValueError(
            f"offload host {host.name!r} has no warm clone at {host.repo_root}"
        )


def _require_clean_master(host: OffloadHost, ssh: Runner | None) -> None:
    dirty = _git(host, ssh, "status --porcelain")
    if _base_dirty(dirty.stdout, host):
        raise ValueError(f"offload host {host.name!r} warm clone is dirty")
    branch = _git(host, ssh, "rev-parse --abbrev-ref HEAD").stdout.strip()
    if branch != "master":
        raise ValueError(f"offload host {host.name!r} warm clone is not on master")


def _base_dirty(stdout: str, host: OffloadHost) -> bool:
    roots = _ignored_roots(host)
    return any(_porcelain_dirty(line, roots) for line in stdout.splitlines())


def _ignored_roots(host: OffloadHost) -> tuple[str, ...]:
    roots = [".worktrees"]
    workspace = host.workspace_root.rstrip("/")
    if workspace:
        roots.append(workspace)
        relative = _workspace_relative(host.repo_root, workspace)
        if relative:
            roots.append(relative)
    return tuple(roots)


def _workspace_relative(repo_root: str, workspace: str) -> str:
    root = repo_root.rstrip("/")
    if not root or not (workspace == root or workspace.startswith(f"{root}/")):
        return ""
    return workspace[len(root) :].lstrip("/")


def _porcelain_path(line: str) -> str:
    path = line[3:] if len(line) > 3 else line.strip()
    if " -> " in path:
        path = path.split(" -> ", 1)[1]
    return path.strip().strip('"')


def _porcelain_dirty(line: str, roots: tuple[str, ...]) -> bool:
    path = _porcelain_path(line)
    if not path:
        return False
    return not any(path == root or path.startswith(f"{root}/") for root in roots)


def _git(host: OffloadHost, ssh: Runner | None, args: str) -> CommandResult:
    done = ssh_run(host, ssh, f"git -C {shlex.quote(host.repo_root)} {args}")
    if done.returncode != 0:
        raise ValueError(done.stderr.strip() or f"git {args} failed on {host.name!r}")
    return done
