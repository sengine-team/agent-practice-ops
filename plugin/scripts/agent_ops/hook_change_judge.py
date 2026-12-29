"""Judge the commits one hook change would merge."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import hook_change_files as files
from agent_ops.hook_change_files import HookChangeError
from agent_ops.hook_change_profile import (
    check_checker,
    profile_branch,
    profile_weakenings,
)

if TYPE_CHECKING:
    from agent_ops.commands import Runner


@dataclass(frozen=True)
class Change:
    """One dispatch's commits, as a merge base and the exact commit to merge."""

    repo: str
    dispatch: str
    base: str
    tip: str

    @property
    def grant_line(self) -> str:
        return f"hook-change:{self.dispatch}@{self.base}..{self.tip}"


def _git(git: Runner, repo: str, *args: str) -> str:
    done = git(["-C", repo, *args])
    if done.returncode != 0:
        raise HookChangeError(f"git {args[0]} failed")
    return done.stdout


def change_for(git: Runner, where: tuple[str, str], diff: tuple[str, str]) -> Change:
    """Resolve ``diff`` (target, tip). ``where`` is dispatch, repo."""
    (dispatch, repo), (target, tip) = where, diff
    commit = _git(git, repo, "rev-parse", "--verify", f"{tip}^{{commit}}").strip()
    base = _git(git, repo, "merge-base", target, commit).strip()
    return Change(repo, dispatch, base, commit)


def _show(git: Runner, repo: str, commit: str, path: str) -> str | None:
    if not _git(git, repo, "ls-tree", commit, "--", path).strip():
        return None
    return _git(git, repo, "show", f"{commit}:{path}")


def _changed(git: Runner, change: Change) -> list[str]:
    span = f"{change.base}..{change.tip}"
    out = _git(git, change.repo, "diff", "--name-only", "--no-renames", "-z", span)
    return [name for name in out.split("\0") if name]


def profile_hook_paths(git: Runner, repo: str, commit: str) -> list[str]:
    """The ``deny.hook_paths`` of the profile committed at ``commit``."""
    text = _show(git, repo, commit, files.PROFILE)
    if text is None:
        return []
    deny = tomllib.loads(text).get("deny", {})
    return [str(p) for p in deny.get("hook_paths", [])]


def forbidden(git: Runner, change: Change) -> list[str]:
    """The changed hook files that no grant covers."""
    return [path for path in _changed(git, change) if files.other_source(path)]


def protected(git: Runner, change: Change, target: str) -> list[str]:
    """The changed paths that need a grant, or none when there is no checker yet."""
    if _show(git, change.repo, target, files.CHECKER) is None:
        return []
    extra = profile_hook_paths(git, change.repo, target)
    return [
        path
        for path in _changed(git, change)
        if path in files.GRANTABLE
        or any(path == p or (p.endswith("/") and path.startswith(p)) for p in extra)
    ]


def hook_files(git: Runner, change: Change, target: str) -> list[str]:
    """Every changed hook file, whether or not a grant could cover it."""
    named = [p for p in _changed(git, change) if p in files.GRANTABLE]
    found = [*forbidden(git, change), *named, *protected(git, change, target)]
    return list(dict.fromkeys(found))


def _check_file(git: Runner, change: Change, path: str, branch: str) -> list[str]:
    """Check one granted file and return what it weakens."""
    new = _git(git, change.repo, "show", f"{change.tip}:{path}")
    old = _show(git, change.repo, change.base, path)
    if path == files.CHECKER:
        check_checker(new)
        return ["the checker code changes; read its diff for lost refusals"]
    if path == files.PROFILE:
        return [] if old is None else profile_weakenings(old, new)
    files.check_settings(path, old, new, branch)
    return []


def _check_entry(git: Runner, change: Change, path: str, target: str) -> None:
    entry = _git(git, change.repo, "ls-tree", change.tip, "--", path)
    if not entry.startswith("100644 "):
        raise HookChangeError(f"{path} must stay a regular, non-executable file")
    theirs = _git(git, change.repo, "ls-tree", target, "--", path)
    if theirs != _git(git, change.repo, "ls-tree", change.base, "--", path):
        raise HookChangeError(f"{path} moved on the target; merge it and review again")


def judge(git: Runner, change: Change, target: str) -> list[str]:
    """Check the content of a change and return its weakening lines."""
    paths = protected(git, change, target)
    if other := forbidden(git, change):
        raise HookChangeError(f"not grantable: {', '.join(other)}")
    if not paths:
        raise HookChangeError("the commits change no hook file")
    wrong = [p for p in paths if p not in files.GRANTABLE]
    if wrong:
        raise HookChangeError(f"not grantable: {', '.join(wrong)}")
    profile = _show(git, change.repo, change.tip, files.PROFILE)
    if profile is None:
        raise HookChangeError(f"{files.PROFILE} is missing")
    branch = profile_branch(profile)
    weakens: list[str] = []
    for path in paths:
        _check_entry(git, change, path, target)
        weakens += _check_file(git, change, path, branch)
    return [f"hook-change-weakens: {text}" for text in weakens]
