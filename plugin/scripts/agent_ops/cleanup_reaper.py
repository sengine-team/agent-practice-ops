"""Per-sweep auto-reap predicate and cwd filter for ``agent-ops clean``."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup_prune,
    cleanup_supersession,
    dispatch_worktree,
    merge_holds,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.cleanup_proofs import CleanupProofs
    from agent_ops.commands import Runner

type _DWT = dispatch_worktree.DispatchWorktree
type AutoReapCheck = Callable[[_DWT | None, str, Mapping[str, str]], bool]
type CwdFilter = Callable[[_DWT | None, str, tuple[str, ...]], tuple[str, ...]]


@dataclass
class _SweepAutoReaper:
    git: Runner
    proofs: CleanupProofs
    cache: dict[str, bool] = field(default_factory=dict[str, bool])

    def _verified_sup(self, rec: _DWT | None, did: str) -> bool:
        eff = rec.dispatch_id if rec else did
        if not eff or rec is None:
            return False
        if eff in self.cache:
            return self.cache[eff]
        held = self.proofs.held_keys
        proof = (
            None
            if eff in held or rec.branch in held
            else self.proofs.superseded.get(eff)
        )
        ok = proof is not None and cleanup_prune.verify_superseded_worktree(
            self.git, proof, Path(rec.repo), Path(rec.worktree), rec.branch
        )
        self.cache[eff] = ok
        return ok

    def cwd_filter(
        self, rec: _DWT | None, did: str, pane_cwds: tuple[str, ...]
    ) -> tuple[str, ...]:
        if not (rec and rec.worktree and self._verified_sup(rec, did)):
            return (*pane_cwds, rec.worktree if rec else "")
        root = Path(rec.worktree).resolve()
        return tuple(c for c in pane_cwds if not Path(c).resolve().is_relative_to(root))

    def check(self, rec: _DWT | None, did: str, waiting: Mapping[str, str]) -> bool:
        eff = rec.dispatch_id if rec else did
        held = self.proofs.held_keys
        if not eff or eff in held or (rec is not None and rec.branch in held):
            return False
        if self._verified_sup(rec, did):
            return True
        return (
            rec is not None
            and eff not in waiting
            and cleanup_prune.is_clean_patch_landed(
                self.git, Path(rec.repo), Path(rec.worktree), rec.branch
            )
        )


def _never_reap(_rec: _DWT | None, _did: str, _waiting: Mapping[str, str]) -> bool:
    return False


def _default_cwds(
    rec: _DWT | None, _did: str, pane_cwds: tuple[str, ...]
) -> tuple[str, ...]:
    return (*pane_cwds, rec.worktree if rec else "")


def auto_reap_checker(
    state: Path,
    git: Runner,
    *,
    disabled: bool = False,
    now: float | None = None,
) -> tuple[CwdFilter, AutoReapCheck]:
    """Build per-sweep cwd filter and auto-reap predicate for ``agent-ops clean``."""
    if disabled:
        return _default_cwds, _never_reap
    try:
        holds = merge_holds.load_holds(state)
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return _default_cwds, _never_reap
    moment = time.time() if now is None else now
    proofs = cleanup_supersession.resolve_cleanup_proofs(
        holds, dispatch_worktree.load_worktrees(state), state, moment
    )
    reaper = _SweepAutoReaper(git, proofs)
    return reaper.cwd_filter, reaper.check
