"""Remote dispatch worktrees: branch sync, quota, and safe cleanup."""

from __future__ import annotations

import shlex
import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import offload_cleanup
from agent_ops.offload_cleanup import require_hook as require_hook
from agent_ops.offload_cleanup import ssh_fetch, ssh_run
from agent_ops.offload_host import ship_commit
from agent_ops.offload_sync import prepare_warm

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.offload_host import OffloadHost


def prepare_workspace(
    host: OffloadHost,
    dispatch_id: str,
    commit: str,
    *,
    ssh: Runner | None = None,
    local_repo: Path | None = None,
) -> str:
    """Create or reuse ``workspace_root/dispatch-<id>`` on ``dispatch/<id>``."""
    if not host.workspace_root:
        return host.repo_root
    _ = prepare_warm(host, ssh)
    _enforce_quota(host, ssh)
    _ensure_commit(host, commit, ssh, local_repo)
    path = f"{host.workspace_root.rstrip('/')}/dispatch-{dispatch_id}"
    repo, dest, name, rev = map(
        shlex.quote, (host.repo_root, path, f"dispatch/{dispatch_id}", commit)
    )
    command = (
        f"mkdir -p {shlex.quote(host.workspace_root)} && if [ -d {dest} ]; then "
        f'test "$(git -C {dest} rev-parse --abbrev-ref HEAD)" = {name} && '
        f'test "$(git -C {dest} rev-parse HEAD)" = {rev}; '
        f"else git -C {repo} worktree add -B {name} {dest} {rev}; rc=$?; "
        f"git -C {repo} update-ref -d refs/offload/{rev}; exit $rc; fi"
    )
    _ = offload_cleanup.ssh_ok(host, ssh, command, f"could not create workspace {path}")
    return path


def cleanup_workspaces(
    host: OffloadHost,
    *,
    ssh: Runner | None = None,
    now: float | None = None,
    dry_run: bool = False,
) -> tuple[str, ...]:
    """Remove clean, merged, expired dispatch workspaces. Keep dirty or unmerged trees."""
    root = _workspace_root(host)
    if not root:
        return ()
    placed = host if host.workspace_root == root else replace(host, workspace_root=root)
    moment = time.time() if now is None else now
    removed = [
        path
        for path in _workspace_paths(placed, ssh)
        if _take_workspace(placed, path, ssh, moment, dry_run=dry_run)
    ]
    removed.extend(offload_cleanup.leftover_branches(placed, ssh, dry_run))
    return tuple(removed)


def workspace_bytes(host: OffloadHost, ssh: Runner | None = None) -> int:
    """Return the byte size of ``workspace_root``, or 0 when it is absent."""
    root = _workspace_root(host)
    if not root:
        return 0
    q = shlex.quote(root)
    cmd = f"if [ -d {q} ]; then du -sb {q} | awk '{{print $1}}'; else echo 0; fi"
    done = ssh_run(host, ssh, cmd)
    text = done.stdout.strip().splitlines()
    if done.returncode != 0 or not text or not text[-1].isdigit():
        raise ValueError(f"offload host {host.name!r} workspace size could not be read")
    return int(text[-1])


def _enforce_quota(host: OffloadHost, ssh: Runner | None) -> None:
    limit = host.workspace_max_gb
    if limit is None:
        return
    _ = cleanup_workspaces(host, ssh=ssh)
    if workspace_bytes(host, ssh) >= limit * 1024 * 1024 * 1024:
        raise ValueError(f"offload host {host.name!r} is at workspace_max_gb ({limit})")


def _ensure_commit(
    host: OffloadHost, commit: str, ssh: Runner | None, local_repo: Path | None = None
) -> None:
    repo, rev = shlex.quote(host.repo_root), shlex.quote(commit)
    check = f"git -C {repo} cat-file -e {rev}^{{commit}}"
    if ssh_run(host, ssh, check).returncode == 0:
        return
    _ = ssh_fetch(host, ssh, f"git -C {repo} fetch --no-tags origin {rev}")
    if ssh_run(host, ssh, check).returncode == 0:
        return
    err = ship_commit(host, commit, local_repo) if local_repo is not None else ""
    if local_repo is not None and not err and ssh_run(host, ssh, check).returncode == 0:
        return
    detail = f": {err}" if err else ""
    raise ValueError(
        f"offload host {host.name!r} does not have commit {commit}{detail}"
    )


def _workspace_paths(host: OffloadHost, ssh: Runner | None) -> tuple[str, ...]:
    root = shlex.quote(host.workspace_root)
    cmd = f"if [ -d {root} ]; then find {root} -mindepth 1 -maxdepth 1 -type d -name 'dispatch-*' | sort; fi"
    done = offload_cleanup.ssh_ok(
        host, ssh, cmd, f"could not list workspaces for {host.name!r}"
    )
    return tuple(line.strip() for line in done.stdout.splitlines() if line.strip())


def _ready_workspace(host: OffloadHost, path: str, ssh: Runner | None) -> bool:
    quoted, repo = shlex.quote(path), shlex.quote(host.repo_root)
    flag = "rev-parse --path-format=absolute --git-common-dir"
    cmd = f'test "$(git -C {quoted} {flag})" = "$(git -C {repo} {flag})"'
    if ssh_run(host, ssh, cmd).returncode != 0:
        return False
    dirty = ssh_run(host, ssh, f"git -C {quoted} status --porcelain")
    if dirty.returncode != 0 or dirty.stdout.strip():
        return False
    head = ssh_run(host, ssh, f"git -C {quoted} rev-parse --abbrev-ref HEAD")
    if head.returncode != 0 or head.stdout.strip() != _branch_name(path):
        return False
    return not offload_cleanup.cwd_busy(host, path, ssh)


def _take_workspace(
    host: OffloadHost, path: str, ssh: Runner | None, now: float, *, dry_run: bool
) -> bool:
    if not _ready_workspace(host, path, ssh):
        return False
    target = offload_cleanup.integration_branch(host, ssh)
    if not target:
        return False
    branch, repo = _branch_name(path), shlex.quote(host.repo_root)
    proof = offload_cleanup.merged_tip_command(repo, branch, target)
    if not offload_cleanup.ssh_bool(
        host, ssh, proof, f"could not check merge of {branch}"
    ):
        return False
    stamp = ssh_run(host, ssh, f"stat -c %Y {shlex.quote(path)}")
    if stamp.returncode != 0 or not stamp.stdout.strip().isdigit():
        return False
    age = (now - float(stamp.stdout.strip())) / 3600.0
    if (
        age < host.workspace_retention_hours
        or offload_cleanup.keeps_nested(host, path, ssh)
        or offload_cleanup.keeps_ignored(host, path, ssh)
    ):
        return False
    if not dry_run:
        dest = shlex.quote(path)
        ref = shlex.quote(f"refs/heads/{branch}")
        cmd = (
            f"{proof} && "
            f'test "$(git -C {dest} symbolic-ref -q HEAD)" = {ref} && '
            f'test "$(git -C {dest} rev-parse HEAD)" = "$oid" && '
            f"{offload_cleanup.no_nested_command(dest)} && "
            f"git -c status.showUntrackedFiles=normal -C {repo} worktree remove {dest}"
            f"{offload_cleanup.delete_tip_command(repo, branch)}"
        )
        _ = offload_cleanup.ssh_ok(host, ssh, cmd, f"could not remove workspace {path}")
    return True


def _workspace_root(host: OffloadHost) -> str:
    return host.workspace_root or (
        f"{host.repo_root.rstrip('/')}/.worktrees" if host.repo_root else ""
    )


def _branch_name(path: str) -> str:
    return f"dispatch/{path.rstrip('/').rsplit('/', 1)[-1].removeprefix('dispatch-')}"
