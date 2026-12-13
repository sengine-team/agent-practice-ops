"""Remote dispatch worktrees: branch sync, quota, and safe cleanup."""

from __future__ import annotations

import shlex
import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops.offload_cleanup import integration_branch, leftover_branches, ssh_run
from agent_ops.offload_sync import prepare_warm

if TYPE_CHECKING:
    from agent_ops.commands import CommandResult, Runner
    from agent_ops.offload_host import OffloadHost


def prepare_workspace(
    host: OffloadHost,
    dispatch_id: str,
    commit: str,
    *,
    ssh: Runner | None = None,
    now: float | None = None,
) -> str:
    """Create or reuse ``workspace_root/dispatch-<id>`` on ``dispatch/<id>``."""
    if not host.workspace_root:
        return host.repo_root
    _ = prepare_warm(host, ssh)
    _enforce_quota(host, ssh, now)
    _ensure_commit(host, commit, ssh)
    path = f"{host.workspace_root.rstrip('/')}/dispatch-{dispatch_id}"
    branch = f"dispatch/{dispatch_id}"
    repo, dest, name, rev = map(shlex.quote, (host.repo_root, path, branch, commit))
    command = (
        f"mkdir -p {shlex.quote(host.workspace_root)} && if [ -d {dest} ]; then "
        f'test "$(git -C {dest} rev-parse --abbrev-ref HEAD)" = {name} && '
        f'test "$(git -C {dest} rev-parse HEAD)" = {rev}; '
        f"else git -C {repo} worktree add -B {name} {dest} {rev}; fi"
    )
    _ok(ssh_run(host, ssh, command), f"could not create workspace {path}")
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
    removed: list[str] = []
    moment = time.time() if now is None else now
    for path in _workspace_paths(placed, ssh):
        if not _eligible(placed, path, ssh, moment):
            continue
        if not dry_run:
            repo = shlex.quote(placed.repo_root)
            branch = shlex.quote(_branch_name(path))
            target = shlex.quote(integration_branch(placed, ssh))
            command = (
                f"git -C {repo} worktree remove {shlex.quote(path)} && "
                f"git -C {repo} merge-base --is-ancestor {branch} {target} && "
                f"git -C {repo} branch -D {branch}"
            )
            _ok(ssh_run(placed, ssh, command), f"could not remove workspace {path}")
        removed.append(path)
    removed.extend(leftover_branches(placed, ssh, dry_run))
    return tuple(removed)


def workspace_bytes(host: OffloadHost, ssh: Runner | None = None) -> int:
    """Return the byte size of ``workspace_root``, or 0 when it is absent."""
    root = _workspace_root(host)
    if not root:
        return 0
    done = ssh_run(
        host,
        ssh,
        f"if [ -d {shlex.quote(root)} ]; then "
        f"du -sb {shlex.quote(root)} | awk '{{print $1}}'; "
        "else echo 0; fi",
    )
    text = done.stdout.strip().splitlines()
    if done.returncode != 0 or not text or not text[-1].isdigit():
        raise ValueError(f"offload host {host.name!r} workspace size could not be read")
    return int(text[-1])


def _enforce_quota(host: OffloadHost, ssh: Runner | None, now: float | None) -> None:
    limit = host.workspace_max_gb
    if limit is None:
        return
    _ = cleanup_workspaces(host, ssh=ssh, now=now)
    used = workspace_bytes(host, ssh)
    if used >= limit * 1024 * 1024 * 1024:
        raise ValueError(f"offload host {host.name!r} is at workspace_max_gb ({limit})")


def _ensure_commit(host: OffloadHost, commit: str, ssh: Runner | None) -> None:
    repo = shlex.quote(host.repo_root)
    rev = shlex.quote(commit)
    probe = ssh_run(host, ssh, f"git -C {repo} cat-file -e {rev}^{{commit}}")
    if probe.returncode == 0:
        return
    fetched = ssh_run(host, ssh, f"git -C {repo} fetch --no-tags origin {rev}")
    again = ssh_run(host, ssh, f"git -C {repo} cat-file -e {rev}^{{commit}}")
    if fetched.returncode != 0 or again.returncode != 0:
        raise ValueError(f"offload host {host.name!r} does not have commit {commit}")


def _workspace_paths(host: OffloadHost, ssh: Runner | None) -> tuple[str, ...]:
    root = shlex.quote(host.workspace_root)
    done = ssh_run(
        host,
        ssh,
        f"if [ -d {root} ]; then find {root} -mindepth 1 -maxdepth 1 "
        "-type d -name 'dispatch-*' | sort; fi",
    )
    _ok(done, f"could not list workspaces for {host.name!r}")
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
    return not _cwd_busy(host, path, ssh)


def _eligible(host: OffloadHost, path: str, ssh: Runner | None, now: float) -> bool:
    if not _ready_workspace(host, path, ssh):
        return False
    branch = shlex.quote(_branch_name(path))
    target = integration_branch(host, ssh)
    if not target:
        return False
    merged = ssh_run(
        host,
        ssh,
        f"git -C {shlex.quote(host.repo_root)} merge-base --is-ancestor {branch} "
        f"{shlex.quote(target)}",
    )
    if merged.returncode not in {0, 1}:
        raise ValueError(
            merged.stderr.strip() or f"could not check merge of {_branch_name(path)}"
        )
    if merged.returncode != 0:
        return False
    stamp = ssh_run(host, ssh, f"stat -c %Y {shlex.quote(path)}")
    if stamp.returncode != 0 or not stamp.stdout.strip().isdigit():
        return False
    age_hours = (now - float(stamp.stdout.strip())) / 3600.0
    return age_hours >= host.workspace_retention_hours


def _workspace_root(host: OffloadHost) -> str:
    return host.workspace_root or (
        f"{host.repo_root.rstrip('/')}/.worktrees" if host.repo_root else ""
    )


def _ok(done: CommandResult, fallback: str) -> None:
    if done.returncode != 0:
        raise ValueError(done.stderr.strip() or fallback)


def _cwd_busy(host: OffloadHost, path: str, ssh: Runner | None) -> bool:
    script = (
        "import sys; from pathlib import Path\n"
        "root, proc = Path(sys.argv[1]).resolve(), Path('/proc')\n"
        "if not proc.is_dir(): raise SystemExit(0)\n"
        "for e in proc.iterdir():\n"
        " if not e.name.isdigit(): continue\n"
        " try: cwd = (e / 'cwd').readlink().resolve()\n"
        " except OSError: continue\n"
        " if cwd == root or root in cwd.parents: raise SystemExit(0)\n"
        "raise SystemExit(1)\n"
    )
    done = ssh_run(host, ssh, f"python3 -c {shlex.quote(script)} {shlex.quote(path)}")
    return done.returncode != 1


def _branch_name(path: str) -> str:
    name = path.rstrip("/").rsplit("/", 1)[-1]
    return f"dispatch/{name.removeprefix('dispatch-')}"
