"""The run's integration branch, created once by whichever of spawn or
integrate comes first.

``run/<run_id>/integration`` starts at the units repo's HEAD commit when it is
first needed. That commit is recorded once as ``integration_base`` in
``<git common dir>/agent-runs/<run_id>/integration.json`` and never changes,
so a later call (or the other command) builds on the same branch. Worker
branches start from the branch's tip, so they include merged work.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_runs import gitrun, ledger, units
from agent_runs.jsontypes import loads_object
from agent_runs.runs import DIR_MODE, FILE_MODE, atomic_write, file_lock

if TYPE_CHECKING:
    from pathlib import Path

    from agent_runs.commands import Runner

INTEGRATION_FILE = "integration.json"


class IntegrationError(RuntimeError):
    """The integration branch could not be made or read."""


@dataclass(frozen=True)
class Integration:
    """The run's integration branch."""

    branch: str
    base: str  # the commit it started from, recorded once
    tip: str  # where the branch is now


def integration_branch(run_id: str) -> str:
    return f"run/{run_id}/integration"


def unit_branch(run_id: str, unit: str) -> str:
    """The branch a unit's worker commits to."""
    return f"run/{run_id}/{unit}"


def unit_worktree(repo: Path, run_id: str, unit: str) -> Path:
    """The worktree ``spawn`` makes for a unit."""
    return repo / ".worktrees" / f"run-{run_id}-{unit}"


def integrator_worktree(repo: Path, run_id: str) -> Path:
    """The integrator's own worktree, on the integration branch."""
    return repo / ".worktrees" / f"run-{run_id}-integration"


def _recorded(path: Path) -> str | None:
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise IntegrationError(f"{path} cannot be read: {exc}") from exc
    raw = loads_object(text)
    if raw is None:
        raise IntegrationError(f"{path} cannot be read: it is not a JSON object")
    found = raw.get("integration_base")
    if not isinstance(found, str) or not found:
        raise IntegrationError(f"{path} has no integration_base")
    return found


def _rev(git: Runner, repo: Path, ref: str) -> str | None:
    done = git(["-C", str(repo), "rev-parse", "--verify", "-q", ref])
    found = done.stdout.strip()
    return found if done.returncode == 0 and found else None


WORKTREES_IGNORE = ".worktrees/"


def exclude_worktrees(repo: Path) -> None:
    """Add ``.worktrees/`` to the repo's ``info/exclude`` unless it is there,
    so unit and integrator worktrees never show as untracked files in the
    main checkout. Spawn and integrate call it before making a worktree."""
    store = units.store_dir(repo)
    if store is None:
        return
    path = store.parent / "info" / "exclude"
    existed = path.exists()
    try:
        text = path.read_text()
    except FileNotFoundError:
        text = ""
    listed = {line.strip().lstrip("/").rstrip("/") for line in text.splitlines()}
    if WORKTREES_IGNORE.rstrip("/") in listed:
        return
    path.parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    gap = "\n" if text and not text.endswith("\n") else ""
    line = f"{gap}{WORKTREES_IGNORE}\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, FILE_MODE)
    try:
        if not existed:
            os.fchmod(fd, FILE_MODE)  # other uids read the repo too
        _ = os.write(fd, line.encode())
    finally:
        os.close(fd)


def merged_units(repo: Path, run_id: str) -> frozenset[str]:
    """The units merged into the integration branch: each has a ``merged``
    ledger entry whose commit is an ancestor of ``run/<run_id>/integration``.

    Git runs through ``gitrun``, so inside a hook call it shares the call's
    budget. A commit git cannot vouch for, or a spent budget, does not
    count: a gate that asks this fails closed.
    """
    folder = units.units_dir(repo, run_id)
    if folder is None:
        return frozenset()
    ref = f"refs/heads/{integration_branch(run_id)}"
    on_branch: dict[str, bool] = {}
    found: set[str] = set()
    for entry in ledger.read(folder):
        unit, commit = entry.fields.get("unit"), entry.fields.get("commit")
        if entry.kind != ledger.MERGED or not isinstance(unit, str):
            continue
        if not isinstance(commit, str) or not commit:
            continue
        if commit not in on_branch:
            done = gitrun.run_git_result(
                str(repo), "merge-base", "--is-ancestor", commit, ref
            )
            on_branch[commit] = done is not None and done.returncode == 0
        if on_branch[commit]:
            found.add(unit)
    return frozenset(found)


def _resolve_base(
    repo: Path,
    run_id: str,
    git: Runner,
    record: Path,
    base_ref: str | None,
) -> str:
    branch = integration_branch(run_id)
    base = _recorded(record)
    if base is None:
        if _rev(git, repo, f"refs/heads/{branch}") is not None:
            raise IntegrationError(
                f"branch {branch} exists but run {run_id} has "
                "no recorded integration_base; the owner must say which commit it started from"
            )
        wanted = base_ref or "HEAD"
        resolved = _rev(git, repo, wanted)
        if resolved is None:
            raise IntegrationError(f"cannot read {wanted} of {repo}")
        atomic_write(
            record,
            json.dumps(
                {"run": run_id, "branch": branch, "integration_base": resolved},
                indent=1,
            ),
        )
        return resolved
    if base_ref is not None:
        resolved = _rev(git, repo, base_ref)
        if resolved is None:
            raise IntegrationError(f"cannot read {base_ref} of {repo}")
        if resolved != base:
            raise IntegrationError(
                f"run {run_id} already recorded integration_base {base}, "
                f"cannot switch to {base_ref} ({resolved})"
            )
    return base


def ensure_integration(
    repo: Path,
    run_id: str,
    git: Runner,
    *,
    base_ref: str | None = None,
) -> Integration:
    """The integration branch, made from ``base_ref`` or current HEAD if new."""
    folder = units.units_dir(repo, run_id)
    if folder is None:
        raise IntegrationError(f"{repo} is not a git repo")
    branch = integration_branch(run_id)
    ref = f"refs/heads/{branch}"
    record = folder / INTEGRATION_FILE
    folder.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    with file_lock(record):
        base = _resolve_base(repo, run_id, git, record, base_ref)
        tip = _rev(git, repo, ref)
        if tip is None:
            made = git(["-C", str(repo), "branch", branch, base])
            if made.returncode != 0:
                raise IntegrationError(
                    f"cannot create {branch} at {base}: {made.stderr.strip()}"
                )
            tip = _rev(git, repo, ref)
            if tip is None:
                raise IntegrationError(f"cannot read {branch} after creating it")
    return Integration(branch, base, tip)
