"""Warm base clones: dispatch fetch, auto-clone on miss, and fast-forward sync."""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

from agent_ops.offload_cleanup import LaunchRefusedError, ssh_fetch, ssh_run
from agent_ops.offload_host import ship_commit

if TYPE_CHECKING:
    from pathlib import Path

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
    require_clean(host, ssh)
    _ = _git(host, ssh, "fetch --prune origin")
    require_clean(host, ssh)
    fast_forward(host, ssh, "origin/master")
    return host.name


def fast_forward(host: OffloadHost, ssh: Runner | None, target: str) -> None:
    """Fast-forward the checked-out branch to ``target``; never reset or discard."""
    repo, rev = shlex.quote(host.repo_root), shlex.quote(target)
    check = f"git -C {repo} merge-base --is-ancestor"
    if ssh_run(host, ssh, f"{check} {rev} HEAD").returncode == 0:
        return
    if ssh_run(host, ssh, f"{check} HEAD {rev}").returncode != 0:
        raise ValueError(
            f"offload host {host.name!r} warm clone has diverged from {target}"
        )
    _ = _git(host, ssh, f"merge --ff-only --no-overwrite-ignore {rev}")


def sync_base(
    host: OffloadHost,
    landed: tuple[str, str],
    local_repo: Path,
    *,
    ssh: Runner | None = None,
) -> None:
    """Fast-forward the warm clone's integration branch to a landed commit.

    ``landed`` is ``(branch, commit)``. The commit is shipped when the clone lacks it.
    """
    if not is_warm(host, ssh, host.repo_root):
        return
    branch, target = landed
    repo, rev = shlex.quote(host.repo_root), shlex.quote(target)
    have = f"git -C {repo} cat-file -e {rev}^{{commit}}"
    try:
        require_clean(host, ssh, branch)
        lacks = ssh_run(host, ssh, have).returncode != 0
        if lacks and (err := ship_commit(host, target, local_repo)):
            raise ValueError(f"offload host {host.name!r} lacks {target}: {err}")
        fast_forward(host, ssh, target)
    except ValueError as exc:
        why = f"offload launch refused, warm clone not updated: {exc}"
        raise LaunchRefusedError(why) from exc
    _ = ssh_run(host, ssh, f"git -C {repo} update-ref -d refs/offload/{rev}")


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
    if is_warm(host, ssh, named):
        return named
    if named != base and is_warm(host, ssh, base):
        return base
    if not host.keep_warm_repos:
        return named
    _clone_warm(host, ssh, named, clone_url)
    return named


def is_warm(host: OffloadHost, ssh: Runner | None, path: str) -> bool:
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


def require_clean(
    host: OffloadHost, ssh: Runner | None, branch: str = "master"
) -> None:
    """Raise unless the clone is clean and on ``branch``."""
    roots = _ignored_roots(host)
    dirty = _git(host, ssh, "status --porcelain").stdout
    if any(_porcelain_dirty(line, roots) for line in dirty.splitlines()):
        raise ValueError(f"offload host {host.name!r} warm clone is dirty")
    head = _git(host, ssh, "rev-parse --abbrev-ref HEAD").stdout.strip()
    if head != branch:
        raise ValueError(f"offload host {host.name!r} warm clone is not on {branch}")


def _ignored_roots(host: OffloadHost) -> tuple[str, ...]:
    ws, root = host.workspace_root.rstrip("/"), host.repo_root.rstrip("/")
    if not ws:
        return (".worktrees",)
    rel = ws[len(root) :].lstrip("/") if root and ws.startswith(f"{root}/") else ""
    return (".worktrees", ws, rel) if rel else (".worktrees", ws)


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
    run = ssh_fetch if " fetch " in f"{cmd} " else ssh_run
    done = run(host, ssh, cmd)
    if done.returncode != 0:
        raise ValueError(done.stderr.strip() or err)
    return done
