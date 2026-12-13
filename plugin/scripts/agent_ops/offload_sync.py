"""Warm base clones: dispatch fetch, auto-clone on miss, and fast-forward sync."""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

from agent_ops.offload_cleanup import ssh_run

if TYPE_CHECKING:
    from agent_ops.commands import CommandResult, Runner
    from agent_ops.offload_host import OffloadHost


def prepare_warm(
    host: OffloadHost,
    ssh: Runner | None = None,
    *,
    repo_name: str = "",
    clone_url: str = "",
) -> str:
    """Resolve or auto-clone a warm repo and fetch when dispatch sync is on."""
    if not (host.keep_warm_repos or host.sync_on_dispatch or repo_name):
        return host.repo_root
    path = _require_warm(host, ssh, repo_name, clone_url)
    if host.sync_on_dispatch:
        _git(host, ssh, "fetch --prune", path)
    return path


def sync_warm(host: OffloadHost, ssh: Runner | None = None) -> str:
    """Fast-forward a clean warm base clone to origin/master."""
    if not host.keep_warm_repos:
        raise ValueError(f"offload host {host.name!r} does not keep a warm clone")
    _ = _require_warm(host, ssh)
    for step in ("fetch --prune origin", "merge --ff-only origin/master"):
        _require_clean_master(host, ssh)
        _git(host, ssh, step)
    return host.name


def _require_warm(
    host: OffloadHost,
    ssh: Runner | None,
    repo_name: str = "",
    clone_url: str = "",
) -> str:
    if not host.repo_root:
        raise ValueError(f"offload host {host.name!r} has no repo_root")
    base = host.repo_root.rstrip("/") or "/"
    named = f"{base}/{repo_name}" if repo_name else base
    if _is_warm(host, ssh, named):
        return named
    if named != base and _is_warm(host, ssh, base):
        return base
    if not host.keep_warm_repos:
        return named
    _clone_warm(host, ssh, named, clone_url)
    return named


def _is_warm(host: OffloadHost, ssh: Runner | None, path: str) -> bool:
    q = shlex.quote(path)
    cmd = f'test -d {q} && cd -- {q} && test "$(pwd -P)" = "$(git rev-parse --show-toplevel 2>/dev/null || :)"'
    done = ssh_run(host, ssh, cmd)
    if done.returncode not in {0, 1}:
        raise ValueError(done.stderr.strip() or f"ssh check failed on {host.name!r}")
    return done.returncode == 0


def _clone_warm(host: OffloadHost, ssh: Runner | None, path: str, url: str) -> None:
    if not url:
        raise ValueError(f"offload host {host.name!r} has no warm clone at {path}")
    parent = shlex.quote(path.rsplit("/", 1)[0] or "/")
    cmd = f"mkdir -p -- {parent} && git clone -- {shlex.quote(url)} {shlex.quote(path)}"
    _ = _ssh_ok(host, ssh, cmd, f"git clone failed on {host.name!r}")


def _require_clean_master(host: OffloadHost, ssh: Runner | None) -> None:
    roots = _ignored_roots(host)
    dirty = _git(host, ssh, "status --porcelain").stdout
    if any(_porcelain_dirty(line, roots) for line in dirty.splitlines()):
        raise ValueError(f"offload host {host.name!r} warm clone is dirty")
    branch = _git(host, ssh, "rev-parse --abbrev-ref HEAD").stdout.strip()
    if branch != "master":
        raise ValueError(f"offload host {host.name!r} warm clone is not on master")


def _ignored_roots(host: OffloadHost) -> tuple[str, ...]:
    roots = [".worktrees"]
    workspace = host.workspace_root.rstrip("/")
    if workspace:
        roots.append(workspace)
        root = host.repo_root.rstrip("/")
        if root and (workspace == root or workspace.startswith(f"{root}/")):
            rel = workspace[len(root) :].lstrip("/")
            if rel:
                roots.append(rel)
    return tuple(roots)


def _porcelain_dirty(line: str, roots: tuple[str, ...]) -> bool:
    path = line[3:] if len(line) > 3 else line.strip()
    path = (path.split(" -> ", 1)[1] if " -> " in path else path).strip().strip('"')
    return bool(path) and not any(
        path == root or path.startswith(f"{root}/") for root in roots
    )


def _git(
    host: OffloadHost, ssh: Runner | None, args: str, path: str = ""
) -> CommandResult:
    cmd = f"git -C {shlex.quote(path or host.repo_root)} {args}"
    return _ssh_ok(host, ssh, cmd, f"git {args} failed on {host.name!r}")


def _ssh_ok(host: OffloadHost, ssh: Runner | None, cmd: str, err: str) -> CommandResult:
    done = ssh_run(host, ssh, cmd)
    if done.returncode != 0:
        raise ValueError(done.stderr.strip() or err)
    return done
