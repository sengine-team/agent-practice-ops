"""Verify Git safety for temporary directories before bounded removal."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from agent_ops.commands import Runner

_REFS = ("refs/heads/master", "refs/remotes/origin/master", "refs/heads/main")


def _internal_remotes(argv: list[str], base: Path, git: Runner) -> bool:
    remotes = git([*argv, "remote", "-v"])
    if remotes.returncode:
        return False
    urls = (
        p[1].removeprefix("file://")
        for r in remotes.stdout.splitlines()
        if len(p := r.split()) >= 2
    )
    return all(
        u.startswith("/") and Path(u).resolve().is_relative_to(base) for u in urls
    )


def _disposable_git(
    argv: list[str], base: Path, sources: tuple[Path, ...], git: Runner
) -> bool:
    if not _internal_remotes(argv, base, git):
        return False
    roots = git([*argv, "rev-list", "--max-parents=0", "--all"])
    if roots.returncode:
        return False
    shas = [sha for sha in roots.stdout.splitlines() if sha]
    ext = [s for s in sources if not s.resolve().is_relative_to(base)]
    return not any(
        (hit := git(["-C", str(s), "for-each-ref", "--count=1", "--contains", sha]))
        and hit.returncode == 0
        and hit.stdout.strip()
        for s in ext
        for sha in shas
    )


def git_safe(
    path: Path, sources: tuple[Path, ...], git: Runner, *, root: Path | None = None
) -> bool:
    base = path if root is None else root
    argv = ["--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(path)]
    top = git([*argv, "rev-parse", "--show-toplevel"])
    if top.returncode or top.stdout.rstrip("\n") != str(path):
        return False
    if (path / ".git").is_file():
        common = git([*argv, "rev-parse", "--git-common-dir"])
        if common.returncode or not (
            path / common.stdout.strip()
        ).resolve().is_relative_to(base):
            return False
    if _disposable_git(argv, base, sources, git):
        return True
    status = git([*argv, "status", "--porcelain", "--untracked-files=all", "--ignored"])
    if status.returncode or status.stdout:
        return False
    head = git([*argv, "rev-parse", "--verify", "HEAD^{commit}"])
    sha = head.stdout.strip()
    return head.returncode == 0 and any(
        git(["-C", str(s), "merge-base", "--is-ancestor", sha, ref]).returncode == 0
        for s in sources
        if not s.resolve().is_relative_to(base)
        for ref in _REFS
    )


def git_runner() -> Runner:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return make_runner("git", env=env, inherit_env=False)
