"""Leftover merged dispatch branches and shared remote workspace SSH."""

from __future__ import annotations

import os
import shlex
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_caches
from agent_ops.commands import make_runner
from agent_ops.offload_host import PEER_SSH

if TYPE_CHECKING:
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
    err = f"could not list dispatch branches for {host.name!r}"
    listed = ssh_ok(host, ssh, cmd, err)
    return tuple(
        b
        for raw in listed.stdout.splitlines()
        if (b := raw.strip()) and _take_leftover(host, ssh, (repo, target, b, dry_run))
    )


def ssh_bool(host: OffloadHost, ssh: Runner | None, cmd: str, err: str) -> bool:
    """Run one remote predicate command (exit 0/1) and raise ``ValueError`` otherwise."""
    done = ssh_run(host, ssh, cmd)
    if done.returncode not in {0, 1}:
        raise ValueError(done.stderr.strip() or err)
    return done.returncode == 0


def _take_leftover(
    host: OffloadHost, ssh: Runner | None, spec: tuple[str, str, str, bool]
) -> bool:
    repo, target, branch, dry_run = spec
    path = (
        f"{host.workspace_root.rstrip('/')}/dispatch-{branch.removeprefix('dispatch/')}"
    )
    p_err = f"could not check workspace {path}"
    if ssh_bool(host, ssh, f"test -d {shlex.quote(path)}", p_err):
        return False
    cmd = merged_tip_command(repo, branch, target)
    if not dry_run:
        cmd += delete_tip_command(repo, branch)
    return ssh_bool(
        host, ssh, cmd, f"could not check or delete leftover branch {branch}"
    )


def no_nested_command(dest: str) -> str:
    """Exit 3 on a nested ``.git`` below ``dest``, 4 when the search itself fails.

    An empty regular ``.git`` file does not count, as in ``holds_nested_repo``.
    """
    return (
        f"{{ found=$(find {dest} -mindepth 2 -name .git "
        "! \\( -type f -empty \\) -print -quit); rc=$?; "
        'if test -n "$found"; then (exit 3); '
        'elif test "$rc" -ne 0; then (exit 4); fi; }'
    )


def keeps_nested(host: OffloadHost, path: str, ssh: Runner | None) -> bool:
    """True unless the remote tree is shown free of nested repositories; say so."""
    code = ssh_run(host, ssh, no_nested_command(shlex.quote(path))).returncode
    if code == 0:
        return False
    why = (
        "it holds a nested repository"
        if code == 3
        else f"the check for nested repositories failed (exit {code})"
    )
    _ = sys.stderr.write(f"agent-ops: kept {path} on {host.name!r}: {why}\n")
    return True


def keeps_ignored(host: OffloadHost, path: str, ssh: Runner | None) -> bool:
    """True unless every ignored file in the remote tree is a cache; say so.

    Names are judged here, so a remote folder marked only by ``CACHEDIR.TAG``
    counts as unsaved.
    """
    cmd = f"git -C {shlex.quote(path)} ls-files -oi --exclude-standard -z"
    listed = ssh_run(host, ssh, cmd)
    is_cache = clean_caches.checker(Path(os.devnull))  # no local folder is read
    # A name ending in "/" is a nested repository, which its own check keeps.
    unsaved = [
        n
        for n in listed.stdout.split("\0")
        if n and not n.endswith("/") and not is_cache(Path(n))
    ]
    if listed.returncode == 0 and not unsaved:
        return False
    why = (
        f"removal would delete {len(unsaved)} ignored file(s), including "
        f"{', '.join(map(repr, unsaved[:5]))}"
        if listed.returncode == 0
        else f"its ignored files could not be listed (exit {listed.returncode})"
    )
    _ = sys.stderr.write(f"agent-ops: kept {path} on {host.name!r}: {why}\n")
    return True


def merged_tip_command(repo: str, branch: str, target: str) -> str:
    """Capture the branch OID before testing ancestry of that exact commit."""
    ref = shlex.quote(f"refs/heads/{branch}")
    base = shlex.quote(f"refs/heads/{target}")
    return (
        f"oid=$(git -C {repo} show-ref --hash --verify {ref}) || exit 2; "
        f'git -C {repo} merge-base --is-ancestor "$oid" {base}'
    )


def delete_tip_command(repo: str, branch: str) -> str:
    """Delete only the inspected OID after checking all registered worktrees."""
    ref = shlex.quote(f"refs/heads/{branch}")
    line = shlex.quote(f"branch refs/heads/{branch}")
    return (
        f" || exit $?; listed=$(git -C {repo} worktree list --porcelain) || exit 2; "
        f'if printf "%s\\n" "$listed" | grep -Fx -- {line} >/dev/null; then exit 1; fi; '
        f'git -C {repo} update-ref -d {ref} "$oid" || exit 2'
    )


def integration_branch(host: OffloadHost, ssh: Runner | None) -> str:
    """Prefer the owner repositories' master branch, with main as a fallback."""
    repo = shlex.quote(host.repo_root)
    err = f"could not read integration branch on {host.name!r}"
    for name in ("master", "main"):
        if ssh_bool(host, ssh, f"git -C {repo} rev-parse --verify -q {name}", err):
            return name
    return ""


def ssh_run(host: OffloadHost, ssh: Runner | None, command: str) -> CommandResult:
    """Run one remote command on ``host.ssh_host`` over this machine's SSH master."""
    args = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host.ssh_host, command)
    return (make_runner(PEER_SSH, seconds=120.0) if ssh is None else ssh)(args)


FETCH_ATTEMPTS = 4
FETCH_PAUSE = 1.0
_REF_LOCK = ("cannot lock ref", "unable to update local ref", ".lock': File exists")


def ssh_fetch(host: OffloadHost, ssh: Runner | None, command: str) -> CommandResult:
    """Run a remote ``git fetch``, retrying while a parallel fetch holds a ref lock."""
    done = ssh_run(host, ssh, command)
    for attempt in range(1, FETCH_ATTEMPTS):
        if done.returncode == 0 or not any(m in done.stderr for m in _REF_LOCK):
            break
        time.sleep(FETCH_PAUSE * attempt)
        done = ssh_run(host, ssh, command)
    return done


def ssh_ok(
    host: OffloadHost, ssh: Runner | None, command: str, fallback: str
) -> CommandResult:
    """Run one remote command and raise ``ValueError`` on failure."""
    done = ssh_run(host, ssh, command)
    if done.returncode != 0:
        raise ValueError(done.stderr.strip() or fallback)
    return done


class LaunchRefusedError(Exception):
    """An offload launch that must stop; it never falls back to another host."""


_HOOK_CHECK = (
    "for ref in $(grep -ohE '[A-Za-z0-9_./-]+:agent_verify/check[.]py' "
    ".claude/settings.json .claude/settings.local.json .codex/hooks.json "
    '2>/dev/null | sort -u); do git cat-file -e "$ref" || '
    '{ echo "$ref"; exit 3; }; done'
)


def require_hook(host: OffloadHost, path: str, *, ssh: Runner | None = None) -> None:
    """Refuse a workspace whose checker hook names a checker git cannot load."""
    done = ssh_run(host, ssh, f"cd -- {shlex.quote(path)} && {{ {_HOOK_CHECK}; }}")
    if done.returncode == 0:
        return
    why = done.stdout.strip() if done.returncode == 3 else done.stderr.strip()
    raise LaunchRefusedError(
        f"offload launch refused: the checker hook in {path} on {host.name!r} "
        f"cannot be loaded ({why or done.returncode})"
    )


def cwd_busy(host: OffloadHost, path: str, ssh: Runner | None) -> bool:
    """Return True when any remote process currently has ``path`` as or under its cwd."""
    script = (
        "import sys; from pathlib import Path\n"
        "r, p = Path(sys.argv[1]).resolve(), Path('/proc')\n"
        "if not p.is_dir(): raise SystemExit(0)\n"
        "for e in (x for x in p.iterdir() if x.name.isdigit()):\n"
        " try: c = (e / 'cwd').readlink().resolve()\n"
        " except OSError: continue\n"
        " if c == r or r in c.parents: raise SystemExit(0)\n"
        "raise SystemExit(1)\n"
    )
    cmd = f"python3 -c {shlex.quote(script)} {shlex.quote(path)}"
    return ssh_run(host, ssh, cmd).returncode != 1
