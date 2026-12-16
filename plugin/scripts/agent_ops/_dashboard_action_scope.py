"""Resolve a dashboard hold target to its canonical landing lock and revision."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import dispatch_worktree, integrate, runs
from agent_ops._dashboard_action_requests import revision_for

if TYPE_CHECKING:
    from contextlib import AbstractContextManager


class LandingScope(NamedTuple):
    lock: str
    keys: tuple[str, ...]
    revision: str | None
    repo: str
    branch: str | None = None


class LandingScopes:
    _root: Path

    def __init__(self, root: Path) -> None:
        self._root = root

    def dispatch(self, key: str) -> dispatch_worktree.DispatchWorktree | None:
        matches = [
            rec
            for rec in dispatch_worktree.load_worktrees(self._root)
            if key in (rec.dispatch_id, rec.branch)
        ]
        return matches[0] if len(matches) == 1 else None

    def scope(
        self,
        key: str,
        *,
        review: bool = False,
    ) -> LandingScope | None:
        if (rec := self.dispatch(key)) is not None:
            lock = f"dispatch:{Path(rec.repo).resolve()}"
            tip = dispatch_worktree.hold_revision(rec, self._root) if review else None
            revision = (
                revision_for((rec.repo, rec.branch, rec.base_commit, tip))
                if tip
                else None
            )
            return LandingScope(
                lock,
                (rec.dispatch_id, rec.branch),
                revision,
                Path(rec.repo).name,
                rec.branch,
            )
        pieces = key.split("/")
        run_id = pieces[1] if len(pieces) == 3 and pieces[0] == "run" else key
        run = runs.load_run(run_id)
        if run is None or not run.units_repo:
            return None
        repo = Path(run.units_repo)
        folder = integrate.run_hold_folder(repo, run_id)
        if folder is None:
            return None
        revision = (
            integrate.run_hold_revision(repo, run_id)
            if review and run.status == "running"
            else None
        )
        return LandingScope(f"run:{folder.resolve()}", (run_id,), revision, repo.name)

    def lock(self, key: str) -> AbstractContextManager[None]:
        kind, _, raw_path = key.partition(":")
        path = Path(raw_path)
        if kind == "dispatch":
            return dispatch_worktree.dispatch_lock(path, self._root, fail_fast=True)
        return integrate.integration_lock(path, path.name, fail_fast=True)
