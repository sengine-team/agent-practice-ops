"""Start a worker session for one unit of a parallel run, in herdr.

``spawn`` makes the unit's worktree ``<repo>/.worktrees/run-<run>-<unit>`` on
branch ``run/<run>/<unit>``, started from the run's integration branch. It
finds the herdr workspace of the repo (or makes one), opens a tab in the
worktree with ``AGENT_RUNS_RUN_ID``, ``AGENT_RUNS_REPO`` and
``AGENT_RUNS_UNIT`` set through ``herdr tab create --env``, and starts the
agent in that tab's pane. It does not claim the unit: the new session claims
it on its first hook call.

Nothing is undone when a step fails. The error says what exists, and the
owner decides what to remove.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from agent_runs import claims, ledger, units
from agent_runs.integration import IntegrationError, ensure_integration

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_runs.commands import CommandResult, Runner

Kind = Literal["claude", "codex", "grok"]
KINDS: tuple[Kind, ...] = ("claude", "codex", "grok")
AGENT_NAME_MAX = 32
_AGENT_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")


class SpawnError(RuntimeError):
    """The worker could not be started; the message says what exists now."""


class _JsonObject(dict[str, object]):
    """What ``json.loads`` builds for each object, so a type check narrows it."""


@dataclass(frozen=True)
class SpawnResult:
    """What ``spawn`` set up."""

    unit: str
    kind: Kind
    agent: str
    workspace: str
    pane: str
    worktree: Path
    branch: str
    new_workspace: bool  # the workspace was made for this spawn
    reused_worktree: bool  # a live claim already held the worktree


def parse_kind(text: str) -> Kind | None:
    for kind in KINDS:
        if kind == text:
            return kind
    return None


def worktree_path(repo: Path, run_id: str, unit: str) -> Path:
    return repo / ".worktrees" / f"run-{run_id}-{unit}"


def unit_branch(run_id: str, unit: str) -> str:
    return f"run/{run_id}/{unit}"


def agent_name(run_id: str, unit: str) -> str:
    """``ar-<last 4 hex digits of the run id>-<unit>``, at most 32 characters."""
    digits = re.sub(r"[^0-9a-f]", "", run_id.lower())[-4:]
    name = f"ar-{digits}-{unit}" if digits else f"ar-{unit}"
    return name[:AGENT_NAME_MAX]


# ---------------------------------------------------------------- herdr JSON


def _items(value: object) -> list[object]:
    return cast("list[object]", value) if isinstance(value, list) else []


def _field(item: object, key: str) -> str:
    if isinstance(item, _JsonObject):
        found = item.get(key)
        if isinstance(found, str):
            return found
    return ""


def _result(done: CommandResult, what: str) -> _JsonObject:
    """The ``result`` object of a herdr reply, or a SpawnError."""
    if done.returncode != 0:
        raise SpawnError(f"{what} failed ({done.returncode}): {done.stderr.strip()}")
    try:
        raw: object = json.loads(done.stdout, object_pairs_hook=_JsonObject)
    except ValueError as exc:
        raise SpawnError(f"{what} gave no JSON: {exc}") from exc
    found = raw.get("result") if isinstance(raw, _JsonObject) else None
    if not isinstance(found, _JsonObject):
        raise SpawnError(f"{what} gave no result object")
    return found


def _created(done: CommandResult, what: str) -> tuple[str, str]:
    """``(workspace id, pane id)`` of a ``tab create`` or ``workspace create``
    reply: ``.result.root_pane.pane_id`` and its ``workspace_id``."""
    root = _result(done, what).get("root_pane")
    pane = _field(root, "pane_id")
    if not pane:
        raise SpawnError(f"{what} gave no root_pane.pane_id")
    return _field(root, "workspace_id"), pane


# ------------------------------------------------------------------- git


def _git(git: Runner, repo: Path, *args: str) -> CommandResult:
    return git(["-C", str(repo), *args])


def _main_checkout(repo: Path, git: Runner) -> Path:
    """The folder that holds the repo's ``.git``; ``repo`` when git can't say."""
    done = _git(git, repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    common = Path(done.stdout.strip())
    if done.returncode == 0 and common.name == ".git":
        return common.parent
    return repo


def _branch_exists(git: Runner, repo: Path, branch: str) -> bool:
    ref = f"refs/heads/{branch}"
    return _git(git, repo, "rev-parse", "--verify", "-q", ref).returncode == 0


# ----------------------------------------------------------------- workspace


def _find_workspace(repo: Path, main: Path, herdr: Runner) -> str | None:
    """The herdr workspace with a pane in the repo or its main checkout.

    Several match: the one labelled with the project's folder name wins,
    else the first. None when no pane is there.
    """
    wanted = {repo, repo.resolve(), main, main.resolve()}
    panes = _items(_result(herdr(["pane", "list"]), "herdr pane list").get("panes"))
    found: list[str] = []
    for pane in panes:
        workspace = _field(pane, "workspace_id")
        if workspace and Path(_field(pane, "cwd")) in wanted and workspace not in found:
            found.append(workspace)
    if len(found) <= 1:
        return found[0] if found else None
    listed = _result(herdr(["workspace", "list"]), "herdr workspace list")
    names = {main.name, repo.name}
    for item in _items(listed.get("workspaces")):
        if _field(item, "workspace_id") in found and _field(item, "label") in names:
            return _field(item, "workspace_id")
    return found[0]


def _env_args(run_id: str, repo: Path, unit: str) -> list[str]:
    pairs = (
        ("AGENT_RUNS_RUN_ID", run_id),
        ("AGENT_RUNS_REPO", str(repo)),
        ("AGENT_RUNS_UNIT", unit),
    )
    return [arg for key, value in pairs for arg in ("--env", f"{key}={value}")]


# --------------------------------------------------------------------- spawn


def _refuse_reason(repo: Path, run_id: str, unit: str, now: float) -> str | None:
    refused = claims.why_not(repo, run_id, unit, now)
    if refused is None:
        return None
    nexts = claims.next_claimable(repo, run_id, now)
    return claims.refusal_text(run_id, unit, refused, nexts)


def _make_worktree(
    repo: Path, run_id: str, unit: str, worktree: Path, git: Runner
) -> str:
    """Make the unit's worktree and branch from the integration tip; the branch."""
    try:
        integration = ensure_integration(repo, run_id, git)
    except IntegrationError as exc:
        raise SpawnError(str(exc)) from exc
    branch = unit_branch(run_id, unit)
    made = _git(
        git, repo, "worktree", "add", "-b", branch, str(worktree), integration.tip
    )
    if made.returncode != 0:
        raise SpawnError(f"git worktree add failed: {made.stderr.strip()}")
    return branch


def _partial(what: str, worktree: Path, branch: str, **ids: str) -> str:
    """The text of a failure after the worktree exists."""
    made = ", ".join(f"{key} {value}" for key, value in ids.items() if value)
    return (
        f"{what}. Left in place: worktree {worktree}, branch {branch}"
        + (f", herdr {made}" if made else "")
        + ". Nothing was removed; the owner decides what to clean up."
    )


def spawn(
    repo: Path,
    run_id: str,
    unit: str,
    kind: Kind,
    herdr: Runner,
    git: Runner,
    *,
    now: float | None = None,
) -> SpawnResult:
    """Start a worker for ``unit``; raises ``SpawnError`` when it cannot.

    ``herdr`` and ``git`` take the argument list without the program name.
    """
    moment = time.time() if now is None else now
    if units.UNIT_ID.fullmatch(unit) is None:
        raise SpawnError(f"unit id {unit!r} must match [a-z0-9-]+")
    name = agent_name(run_id, unit)
    if _AGENT_NAME.fullmatch(name) is None:
        raise SpawnError(f"cannot make a herdr agent name from {name!r}")
    worktree = worktree_path(repo, run_id, unit)
    branch = unit_branch(run_id, unit)
    held = next(
        (c for c in claims.live_claims(repo, run_id, moment) if c.unit == unit), None
    )
    reused = held is not None and Path(held.worktree) == worktree
    if not reused:
        if worktree.exists() or _branch_exists(git, repo, branch):
            raise SpawnError(
                f"worktree {worktree} or branch {branch} already exists, and no live "
                "claim on this unit holds it. Remove it or pick another unit."
            )
        reason = _refuse_reason(repo, run_id, unit, moment)
        if reason is not None:
            raise SpawnError(reason)
        branch = _make_worktree(repo, run_id, unit, worktree, git)
    elif held is not None:
        branch = held.branch
    main = _main_checkout(repo, git)
    common = ["--no-focus", *_env_args(run_id, repo, unit)]
    created = False
    try:
        workspace = _find_workspace(repo, main, herdr)
        if workspace is None:
            made = herdr(
                [
                    *("workspace", "create", "--cwd", str(worktree)),
                    *("--label", main.name),
                    *common,
                ]
            )
            workspace, pane = _created(made, "herdr workspace create")
            created = True
        else:
            made = herdr(
                [
                    *("tab", "create", "--workspace", workspace),
                    *("--cwd", str(worktree), "--label", unit),
                    *common,
                ]
            )
            _, pane = _created(made, "herdr tab create")
    except SpawnError as exc:
        raise SpawnError(_partial(str(exc), worktree, branch)) from exc
    start = ["agent", "start", name, "--kind", kind, "--pane", pane]
    if kind == "codex":
        start += ["--", "--no-daemon"]
    started = herdr(start)
    if started.returncode != 0:
        raise SpawnError(
            _partial(
                f"herdr agent start failed ({started.returncode}): "
                f"{started.stderr.strip()}",
                worktree,
                branch,
                workspace=workspace,
                pane=pane,
            )
        )
    folder = units.units_dir(repo, run_id)
    if folder is not None:
        ledger.append(
            folder,
            "spawn",
            moment,
            unit=unit,
            agent_kind=kind,  # `kind` is the ledger entry's own field
            agent=name,
            pane=pane,
            workspace=workspace,
            worktree=str(worktree),
            branch=branch,
        )
    return SpawnResult(
        unit, kind, name, workspace, pane, worktree, branch, created, reused
    )


def describe(result: SpawnResult) -> Sequence[str]:
    """Lines for the owner."""
    return [
        f"Spawned {result.kind} agent {result.agent} for unit {result.unit}.",
        f"  worktree {result.worktree} on branch {result.branch}",
        f"  herdr workspace {result.workspace}, pane {result.pane}"
        + (" (workspace made for it)" if result.new_workspace else ""),
        "The session claims the unit on its first hook call.",
    ]
