"""Unlocked Git prefetch helpers for scope gates."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import claims, integration
from agent_ops.gates import common_dir, git_root
from agent_ops.gitrun import run_git
from agent_ops.hosts import (
    POST_EVENTS,
    TOOL_EVENTS,
    HookInput,
    repo_target,
    restore_targets,
)
from agent_ops.runs import env_run_id, load_run, load_session
from agent_ops.units import store_dir

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.claims import Claim
    from agent_ops.declare import Run
    from agent_ops.runs import SessionState

UNIT_ENV = "AGENT_RUNS_UNIT"


def same_repo(target: Path, repo: Path) -> bool:
    """Whether a path is in some worktree of ``repo``. Starts no git
    subprocess, so it is safe under the locks."""
    root = git_root(str(target))
    store = store_dir(repo)  # cached by prefetch
    if not root or store is None:
        return False
    return common_dir(Path(root)) == store.parent


@dataclass(frozen=True)
class Fetched:
    """Git answers gathered before the session and run locks are taken."""

    claim: Claim | None = None
    wanted: bool = False
    changed: list[str] | None = None
    snapshot: tuple[str, ...] = ()
    tree: str = ""
    branch: str = ""
    base: str | None = None
    integrator_of: str = ""  # a run this session may now be integrator of
    renewal_run: str = ""
    merged: frozenset[str] | None = None
    config_changed: list[str] | None = None
    # Protected paths in this command whose HEAD blob matches the claim base.
    head_matches_base: frozenset[str] = frozenset()


def units_run(run_id: str | None) -> Run | None:
    run = load_run(run_id) if run_id is not None else None
    if run is None or run.units_repo is None or run.status == "ended":
        return None
    return run


def call_cwd(call: HookInput) -> str:
    """The shell's selected directory, falling back to the hook directory."""
    selected = call.tool_input.get("workdir", call.tool_input.get("cwd", ""))
    if not isinstance(selected, str) or not selected:
        return call.cwd
    try:
        path = Path(selected)
        return str(path if path.is_absolute() else Path(call.cwd) / path)
    except (OSError, RuntimeError, ValueError):
        return call.cwd


def _prefetch_config_changes(call: HookInput, repo: Path) -> list[str] | None:
    """Changed tracked paths after a shell call, before the hook takes locks."""
    if call.name not in POST_EVENTS or not call.is_shell:
        return None
    tree = git_root(call_cwd(call))
    if not tree or not same_repo(Path(tree), repo):
        return None
    return claims.scope_changes(repo, tree, "HEAD")


def prefetch_claim(
    call: HookInput, session_id: str, environ: Mapping[str, str], now: float
) -> Fetched:
    saved = load_session(session_id)
    run_id = saved.run_id if saved is not None else None
    run = units_run(run_id or env_run_id(environ))
    if run is None or run.units_repo is None:
        return Fetched()
    repo = Path(run.units_repo)
    mine = claims.held_by(repo, run.id, session_id)
    if mine is None:
        return _prefetch_unclaimed(call, saved, run, repo, environ)
    fetched = _prefetch_held(call, saved, mine, repo)
    active_event = call.name in TOOL_EVENTS or call.name == "UserPromptSubmit"
    if not active_event or not claims.renew_due(mine, now):
        return fetched
    merged = integration.merged_units(repo, run.id)
    return replace(fetched, renewal_run=run.id, merged=merged)


def _prefetch_held(
    call: HookInput, saved: SessionState | None, mine: Claim, repo: Path
) -> Fetched:
    pending = saved is not None and bool(saved.out_of_scope)
    wanted = (call.name in POST_EVENTS and call.is_shell) or (
        call.name == "PreToolUse" and pending
    )
    return Fetched(
        wanted=wanted,
        snapshot=tuple(saved.out_of_scope) if wanted and saved is not None else (),
        claim=mine,
        changed=claims.scope_changes(repo, mine.worktree, mine.base)
        if wanted
        else None,
        head_matches_base=_head_matches_base(call, mine),
    )


def _head_matches_base(call: HookInput, mine: Claim) -> frozenset[str]:
    """Command paths whose tree at HEAD equals the claim base.

    Computed before the session lock. An empty set denies a HEAD restore.
    A directory matches only when none of its children differ.
    """
    names = _head_restore_names(call)
    diff = _base_head_names(mine, names) if names is not None else None
    if names is None or diff is None:
        return frozenset()
    return frozenset(name for name in names if _tree_same(name, diff))


def _head_restore_names(call: HookInput) -> list[str] | None:
    if call.name != "PreToolUse" or not call.is_shell:
        return None
    targets = restore_targets(call.command, "HEAD", clean=False)
    if not targets:
        return None
    plain = [repo_target(path) for path in targets]
    if any(path is None for path in plain):
        return None
    return [path for path in plain if path is not None]


def _base_head_names(mine: Claim, names: list[str]) -> set[str] | None:
    """Paths that differ between the claim base and HEAD. None if git fails.

    Repo diff aliases and external diff drivers are disabled so they cannot
    hide a changed blob.
    """
    diff = run_git(
        mine.worktree,
        "-c",
        "alias.diff=",
        "-c",
        "diff.external=",
        "diff",
        "--no-ext-diff",
        "--name-only",
        "--no-renames",
        "-z",
        mine.base,
        "HEAD",
        "--",
        *names,
    )
    if diff is None:
        return None
    return {path for path in diff.split("\0") if path}


def _tree_same(name: str, differed: set[str]) -> bool:
    prefix = f"{name}/"
    return not any(path == name or path.startswith(prefix) for path in differed)


def _prefetch_unclaimed(
    call: HookInput,
    saved: SessionState | None,
    run: Run,
    repo: Path,
    environ: Mapping[str, str],
) -> Fetched:
    """The git answers a first claim will need, or none if it cannot apply."""
    changed = _prefetch_config_changes(call, repo)
    unit = environ.get(UNIT_ENV, "").strip()
    if not unit or env_run_id(environ) != run.id or (saved and saved.held_unit):
        return Fetched(config_changed=changed)
    tree = git_root(call.cwd)
    if not tree or not same_repo(Path(tree), repo):
        return Fetched(config_changed=changed)
    return Fetched(
        tree=tree,
        branch=claims.current_branch(tree),
        base=claims.branch_base(tree, run.id),
        merged=integration.merged_units(repo, run.id),
        config_changed=changed,
    )
