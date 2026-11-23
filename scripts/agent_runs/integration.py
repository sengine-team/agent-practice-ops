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
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_runs import units
from agent_runs.jsontypes import loads_object
from agent_runs.runs import DIR_MODE, atomic_write, file_lock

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


def ensure_integration(repo: Path, run_id: str, git: Runner) -> Integration:
    """The integration branch, made from the repo's current HEAD if it is new.

    The base is written before the branch is made, so a call that stops
    between the two is finished by the next one from the same commit.
    Raises ``IntegrationError`` when the branch exists without a record,
    since its base is then unknown.
    """
    folder = units.units_dir(repo, run_id)
    if folder is None:
        raise IntegrationError(f"{repo} is not a git repo")
    branch = integration_branch(run_id)
    ref = f"refs/heads/{branch}"
    record = folder / INTEGRATION_FILE
    folder.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    with file_lock(record):
        base = _recorded(record)
        tip = _rev(git, repo, ref)
        if base is None:
            if tip is not None:
                raise IntegrationError(
                    f"branch {branch} exists but run {run_id} has no recorded "
                    "integration_base; the owner must say which commit it started from"
                )
            base = _rev(git, repo, "HEAD")
            if base is None:
                raise IntegrationError(f"cannot read HEAD of {repo}")
            atomic_write(
                record,
                json.dumps(
                    {"run": run_id, "branch": branch, "integration_base": base},
                    indent=1,
                ),
            )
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
