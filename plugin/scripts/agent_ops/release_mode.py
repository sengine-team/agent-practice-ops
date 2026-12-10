"""Release-mode checks: a ``--mode release`` worker runs only its granted tags and pushes."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.release_auth import ReleaseGrants, grants_from_env, resolve_repo_root
from agent_ops.release_guard import (
    RAW_PUSH_RE,
    RELEASE_MSG,
    GitCall,
    blocks_release,
    is_release_step,
    parse_git,
)
from agent_ops.release_guard import split_segments as split_segments
from agent_ops.release_tags import tag_positionals

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_HEX_RE = re.compile(r"^[0-9a-f]{7,64}$")
_HIDDEN_GIT_RE = re.compile(r"\bgit\b.*\b(?:push|tag)\b")
_CD_MSG = "Release worker must tag and push without `cd`; use `git -C <repo>`."
_META_MSG = (
    "Release worker must spell out tag and push commands without shell expansion."
)
_PUSH_MSG = (
    "Release worker may push only the granted refs, as "
    "`git push <remote> <ref>` with no options and never forced."
)
_TAG_MSG = (
    "Release worker may create only the granted tags, as "
    "`git tag -a <name> <commit> -m <message>`."
)


def tag_allowed(args: Sequence[str], grants: ReleaseGrants) -> bool:
    """True when ``git tag <args>`` creates exactly one granted tag at its commit."""
    positionals = tag_positionals(args)
    if positionals is None or len(positionals) != 2:
        return False
    name, commit = positionals[0], positionals[1].lower()
    hex_ok = bool(_HEX_RE.match(commit))
    return hex_ok and any(
        g.name == name and g.commit.startswith(commit) for g in grants.tags
    )


def push_allowed(args: Sequence[str], grants: ReleaseGrants) -> bool:
    """True when ``git push <remote> <ref>...`` names only granted refs, with no options."""
    if len(args) < 2 or any(a.startswith(("-", "+")) for a in args):
        return False
    granted = {(p.remote, p.ref) for p in grants.pushes}
    return all((args[0], ref) in granted for ref in args[1:])


@dataclass(frozen=True)
class ReleaseCall:
    """A shell call from a ``--mode release`` worker, with the repo it is bound to."""

    command: str
    cwd: str
    repo_root: Path
    grants: ReleaseGrants


def _outside_repo(git: GitCall, call: ReleaseCall) -> bool:
    where = Path(call.cwd)
    dirs = [where, *(where / d for d in git.chdirs)]
    inside = all(d.resolve().is_relative_to(call.repo_root) for d in dirs)
    return git.other_globals or not inside


def _git_step_reason(git: GitCall, call: ReleaseCall) -> str:
    if git.shell_meta:
        return _META_MSG
    if _outside_repo(git, call):
        return f"Release worker may tag and push only inside `{call.repo_root}`."
    if git.sub == "push":
        return "" if push_allowed(git.args, call.grants) else _PUSH_MSG
    return "" if tag_allowed(git.args, call.grants) else _TAG_MSG


def _split_steps(
    segments: Sequence[Sequence[str]],
) -> tuple[list[GitCall], list[Sequence[str]]]:
    steps: list[GitCall] = []
    others: list[Sequence[str]] = []
    for seg in segments:
        git = parse_git(seg)
        if git is not None and is_release_step(git):
            steps.append(git)
        else:
            others.append(seg)
    return steps, others


def _blocked_other(seg: Sequence[str]) -> bool:
    text = shlex.join(seg)
    hidden = parse_git(seg) is None and bool(_HIDDEN_GIT_RE.search(text))
    return hidden or blocks_release(text)


def _unparsed_reason(command: str) -> str:
    unsafe = blocks_release(command) or RAW_PUSH_RE.search(command)
    return RELEASE_MSG if unsafe else ""


def release_mode_reason(call: ReleaseCall) -> str:
    """Deny reason for a release worker's shell call, or empty when it is allowed."""
    segments = split_segments(call.command)
    if segments is None:
        return _unparsed_reason(call.command)
    steps, others = _split_steps(segments)
    if steps and any(seg[0] in ("cd", "pushd") for seg in others):
        return _CD_MSG
    step_reason = next((r for r in (_git_step_reason(g, call) for g in steps) if r), "")
    blocked = any(_blocked_other(seg) for seg in others)
    return step_reason or (RELEASE_MSG if blocked else "")


def shell_reason(
    environ: Mapping[str, str], command: str, cwd: str, *, dispatched: bool
) -> str:
    """Deny reason for a shell call under the release rules, or empty when allowed."""
    mode = (environ.get("AGENT_OPS_MODE") or environ.get("AGENT_RUNS_MODE", "")).strip()
    if not (dispatched and mode == "release"):
        return RELEASE_MSG if blocks_release(command) else ""
    root = resolve_repo_root(environ, cwd)
    return release_mode_reason(
        ReleaseCall(command, cwd, root, grants_from_env(environ))
    )
