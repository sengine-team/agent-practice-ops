"""Find where a worker's branch would conflict with other work of its run.

On every Stop of a worker that holds a claim, the hook test-merges the
worker's branch against the run's integration branch and against every other
live-claimed branch, with ``git merge-tree --write-tree``, which writes no
working tree and moves no ref. Conflicts go to the run's ledger as
``collision`` entries: ``branch`` (the worker's), ``other`` and ``paths``.

An entry is written only when the conflicted paths for a ``(branch, other)``
pair differ from that pair's latest entry, so the same conflict is logged
once, not on every Stop. An entry with no paths says an earlier conflict for
that pair is gone. A collision never denies a call.

The git work runs after the hook releases its session and run locks, within
the hook call's git budget (``gitrun.budget``). When the budget runs out the
remaining pairs are skipped and ``collision-skipped`` is logged.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, TypeGuard

from agent_runs import claims, gitrun, ledger, units
from agent_runs.integration import integration_branch
from agent_runs.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

COLLISION = "collision"

type Pair = tuple[str, str]  # (worker branch, other branch)


def _ref(branch: str) -> str:
    return branch if branch.startswith("refs/") else f"refs/heads/{branch}"


def conflicts(repo: Path, ours: str, theirs: str) -> list[str] | None:
    """The paths a merge of two branches would leave conflicted; None when
    git could not say (a missing branch, a failure, or a spent budget)."""
    done = gitrun.run_git_result(
        str(repo),
        "merge-tree",
        "--write-tree",
        "--name-only",
        "-z",
        "--no-messages",
        _ref(ours),
        _ref(theirs),
    )
    if done is None or done.returncode not in (0, 1):
        return None
    if done.returncode == 0:
        return []
    # The tree id, then one NUL-ended name per conflicted file.
    names = done.stdout.split("\0")[1:]
    return sorted({name for name in names if name})


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _paths(value: object) -> tuple[str, ...]:
    if not _is_list(value):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def latest(entries: Sequence[ledger.Entry]) -> dict[Pair, tuple[str, ...]]:
    """The conflicted paths of each pair's latest ``collision`` entry.

    A pair whose latest entry has no paths had a conflict that is gone.
    """
    found: dict[Pair, tuple[str, ...]] = {}
    for entry in entries:
        if entry.kind != COLLISION:
            continue
        branch, other = entry.fields.get("branch"), entry.fields.get("other")
        if isinstance(branch, str) and isinstance(other, str):
            found[branch, other] = _paths(entry.fields.get("paths"))
    return found


def _others(repo: Path, run_id: str, branch: str, now: float) -> list[str]:
    live = [c.branch for c in claims.live_claims(repo, run_id, now)]
    found = [integration_branch(run_id), *live]
    return [b for b in dict.fromkeys(found) if b and b != branch]


def _skipped(run_id: str, branch: str, left: Sequence[str]) -> None:
    log_event(
        "collision-skipped",
        run=run_id,
        branch=branch,
        reason="the hook's git budget is spent",
        others=list(left),
    )


def collisions(
    repo: Path, run_id: str, branch: str, *, now: float | None = None
) -> list[str]:
    """Paths where ``branch`` conflicts with the integration branch or another
    live-claimed branch, sorted. Writes a ``collision`` ledger entry for each
    pair whose conflicts changed since its latest entry."""
    folder = units.units_dir(repo, run_id)
    if folder is None:
        return []
    moment = time.time() if now is None else now
    others = _others(repo, run_id, branch, moment)
    known: Mapping[Pair, tuple[str, ...]] = latest(ledger.read(folder))
    found: set[str] = set()
    for index, other in enumerate(others):
        if gitrun.spent():
            _skipped(run_id, branch, others[index:])
            break
        paths = conflicts(repo, branch, other)
        if paths is None:
            if gitrun.spent():
                _skipped(run_id, branch, others[index:])
                break
            log_event("collision-git-failed", run=run_id, branch=branch, other=other)
            continue
        found.update(paths)
        if tuple(paths) != known.get((branch, other), ()):
            ledger.append(
                folder, COLLISION, moment, branch=branch, other=other, paths=paths
            )
    return sorted(found)


def worker_stop(repo: Path, run_id: str, session_id: str, now: float) -> None:
    """The Stop check for a worker: its claimed branch against the others.

    The hook queues this to run after its locks are released. A session
    with no live claim, such as the integrator, is not checked.
    """
    mine = claims.held_by(repo, run_id, session_id)
    if mine is None or claims.expired(mine, now) or not mine.branch:
        return
    _ = collisions(repo, run_id, mine.branch, now=now)
