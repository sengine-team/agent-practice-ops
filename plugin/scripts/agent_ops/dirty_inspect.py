"""Read-only git inspection for dirty or unmerged worktrees and checkouts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import dirty_format, dispatch_worktree_store, divisions, divisions_match
from agent_ops.dispatch_worktree_target import integration_branch

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner

type DivisionMap = Mapping[str, divisions.Division]
load_divisions = divisions.load_divisions
_OVERSEE = divisions.OVERSEE_DIVISION


@dataclass(frozen=True)
class DirtyItem:
    """One dirty or unmerged worktree or checkout reported to its division lead."""

    division: str
    repo: str
    worktree: str
    branch: str
    status_summary: str
    diffstat: str
    unmerged_commits: int | None


@dataclass(frozen=True)
class InspectHints:
    """Optional precomputed context for :func:`inspect_dirty_path`."""

    repo: Path | None = None
    branch: str = ""
    base: str | None = None
    division: str = ""
    status_text: str | None = None
    loaded_divisions: DivisionMap | None = None


def _out(git: Runner, path: Path, *args: str) -> str:
    res = git(["-C", str(path), *args])
    return res.stdout.strip() if res.returncode == 0 else ""


def _resolve_repo_root(git: Runner, worktree: Path) -> Path:
    if raw := _out(git, worktree, "rev-parse", "--git-common-dir"):
        path = Path(raw) if Path(raw).is_absolute() else (worktree / raw).resolve()
        if path.name == ".git":
            return path.parent
    return Path(_out(git, worktree, "rev-parse", "--show-toplevel") or worktree)


def _read_branch(git: Runner, worktree: Path) -> str:
    name = _out(git, worktree, "rev-parse", "--abbrev-ref", "HEAD") or "unknown"
    return "(detached)" if name == "HEAD" else name


def _read_diffstat(git: Runner, worktree: Path, porcelain: str) -> str:
    if not porcelain.strip():
        return "none"
    res = git(["-C", str(worktree), "diff", "--shortstat", "HEAD"])
    if res.returncode != 0:
        res = git(["-C", str(worktree), "diff", "--shortstat"])
    return res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else "none"


def _resolve_base(git: Runner, repo: Path, hint: str | None) -> str | None:
    if hint is not None:
        return hint or None
    try:
        return integration_branch(str(repo), git)
    except ValueError:
        return None


def _count_unmerged(
    git: Runner, repo: Path, branch: str, base: str | None
) -> int | None:
    if not base or branch in {"", "(detached)", "unknown"}:
        return None
    text = _out(git, repo, "rev-list", "--count", f"{base}..{branch}")
    return int(text) if text.isdigit() else None


def _resolve_division(repo: Path, hint: str, loaded: DivisionMap | None) -> str:
    divs, want = (
        (divisions.load_divisions() if loaded is None else loaded),
        hint.strip(),
    )
    if want.casefold() == _OVERSEE:
        return _OVERSEE
    if want and (found := divisions.find_division(want, divs)) is not None:
        return found.name
    resolved = divisions_match.resolve_division(repo, divs)
    return _OVERSEE if resolved.standalone else resolved.name


def canon_path(path: str) -> str:
    """Return a canonical path string for deduplication and active-worktree checks."""
    return str(Path(path).resolve()) if path else ""


def active_worktrees(state_dir: Path | None) -> tuple[Path, ...]:
    """Return resolved worktree paths for currently active dispatches."""
    return tuple(
        Path(rec.worktree).resolve()
        for rec in dispatch_worktree_store.load_worktrees(state_dir)
        if rec.status == "active" and rec.worktree
    )


def is_active_worktree(worktree: str, active: tuple[Path, ...]) -> bool:
    """Whether ``worktree`` is inside any currently active dispatch worktree."""
    if not worktree or not active:
        return False
    target = Path(worktree).resolve()
    return any(target == p or target.is_relative_to(p) for p in active)


def inspect_dirty_path(
    git: Runner, worktree: Path, hints: InspectHints | None = None
) -> DirtyItem:
    """Inspect one dirty or unmerged git worktree or checkout for reporting."""
    cfg, git = InspectHints() if hints is None else hints, dirty_format.read_only(git)
    repo = cfg.repo if cfg.repo is not None else _resolve_repo_root(git, worktree)
    branch = cfg.branch or _read_branch(git, worktree)
    porcelain = cfg.status_text
    if porcelain is None:
        res = git(["-C", str(worktree), "status", "--porcelain"])
        porcelain = res.stdout if res.returncode == 0 else dirty_format.STATUS_FAILED
    return DirtyItem(
        division=_resolve_division(repo, cfg.division, cfg.loaded_divisions),
        repo=repo.name or str(repo),
        worktree=str(worktree),
        branch=branch,
        status_summary=dirty_format.summarize_status(porcelain),
        diffstat=_read_diffstat(git, worktree, porcelain),
        unmerged_commits=_count_unmerged(
            git, repo, branch, _resolve_base(git, repo, cfg.base)
        ),
    )
