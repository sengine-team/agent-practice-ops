"""Index launch conflicts during one pass through the waiting queue."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, final

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_ops.dispatch_queue_store import QueuedDispatch

type Unit = tuple[str, str]


@dataclass(frozen=True)
class Claim:
    repo: str
    exclusive: bool
    paths: frozenset[str]
    parents: frozenset[str]
    units: frozenset[Unit]
    dispatches: frozenset[str]


def batch(rows: Iterable[QueuedDispatch]) -> dict[str, Claim]:
    """Resolve each distinct repository once during a drain."""
    roots: dict[str, str] = {}
    result: dict[str, Claim] = {}
    for row in rows:
        if row.repo not in roots:
            roots[row.repo] = _root(row.repo)
        result[row.id] = claim(row, roots[row.repo])
    return result


def _root(repo: str) -> str:
    try:
        return str(Path(repo).resolve())
    except (OSError, RuntimeError, ValueError):
        return repo


def claim(row: QueuedDispatch, root: str | None = None) -> Claim:
    """Recovery and replacement launches exclude other work in their repository."""
    paths: frozenset[str] = frozenset(row.write_paths)
    if paths:
        from agent_ops.dispatch_overlap import valid_path

        if not all(map(valid_path, paths)):
            paths = frozenset[str]()
    parents = frozenset(
        path[:i] for path in paths for i, char in enumerate(path) if char == "/"
    )
    dispatches = frozenset(filter(None, (*row.supersedes, row.reserved_dispatch)))
    units: frozenset[Unit] = frozenset()
    if row.plan or row.unit:
        from agent_ops.dispatch_worktree import plan_link_pairs

        try:
            units = frozenset(plan_link_pairs(row.plan, row.unit))
        except ValueError:
            paths = frozenset[str]()
    repo = _root(row.repo) if root is None else root
    return Claim(repo, bool(dispatches) or not paths, paths, parents, units, dispatches)


@dataclass
class _Repo:
    exclusive: bool = False
    paths: set[str] = field(default_factory=set)
    parents: set[str] = field(default_factory=set)
    units: set[Unit] = field(default_factory=set)


@final
class Claims:
    """Index earlier and running rows, preserving FIFO wherever claims intersect."""

    def __init__(self, running: Iterable[Claim]) -> None:
        self._repos: dict[str, _Repo] = {}
        self._dispatches: set[str] = set()
        for item in running:
            self.add(item)

    def add(self, item: Claim) -> None:
        self._dispatches.update(item.dispatches)
        repo = self._repos.get(item.repo)
        if repo is None:
            repo = self._repos[item.repo] = _Repo()
        repo.exclusive |= item.exclusive
        repo.paths.update(item.paths)
        repo.parents.update(item.parents)
        repo.units.update(item.units)

    def blocks(self, item: Claim) -> bool:
        if not self._dispatches.isdisjoint(item.dispatches):
            return True
        repo = self._repos.get(item.repo)
        if repo is None:
            return False
        if item.exclusive or repo.exclusive:
            return True
        return (
            not repo.paths.isdisjoint(item.paths)
            or not repo.paths.isdisjoint(item.parents)
            or not repo.parents.isdisjoint(item.paths)
            or not repo.units.isdisjoint(item.units)
        )
