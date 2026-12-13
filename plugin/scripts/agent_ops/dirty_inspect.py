"""Git inspection for dirty or unmerged worktrees and checkouts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import dirty_format, divisions, divisions_match
from agent_ops.dispatch_worktree_target import integration_branch

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner

type DivisionMap = Mapping[str, divisions.Division]
load_divisions = divisions.load_divisions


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
    reason: str = ""


@dataclass(frozen=True)
class InspectHints:
    """Optional precomputed context for :func:`inspect_dirty_path`."""

    repo: Path | None = None
    branch: str = ""
    base: str | None = None
    division: str = ""
    reason: str = ""
    status_text: str | None = None
    loaded_divisions: DivisionMap | None = None


def _resolve_repo_root(git: Runner, worktree: Path) -> Path:
    common = git(["-C", str(worktree), "rev-parse", "--git-common-dir"])
    raw = common.stdout.strip()
    if common.returncode == 0 and raw:
        path = Path(raw)
        path = path if path.is_absolute() else (worktree / path).resolve()
        if path.name == ".git":
            return path.parent
    top = git(["-C", str(worktree), "rev-parse", "--show-toplevel"])
    return (
        Path(top.stdout.strip())
        if top.returncode == 0 and top.stdout.strip()
        else worktree
    )


def _read_branch(git: Runner, worktree: Path) -> str:
    res = git(["-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"])
    name = res.stdout.strip() if res.returncode == 0 else ""
    return "unknown" if not name else ("(detached)" if name == "HEAD" else name)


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
    res = git(["-C", str(repo), "rev-list", "--count", f"{base}..{branch}"])
    text = res.stdout.strip()
    return int(text) if res.returncode == 0 and text.isdigit() else None


def _resolve_division(repo: Path, hint: str, loaded: DivisionMap | None) -> str:
    divs = divisions.load_divisions() if loaded is None else loaded
    clean_hint = hint.strip()
    if clean_hint:
        if clean_hint.casefold() == divisions.OVERSEE_DIVISION:
            return divisions.OVERSEE_DIVISION
        found = divisions.find_division(clean_hint, divs)
        if found is not None:
            return found.name
    resolved = divisions_match.resolve_division(repo, divs)
    return divisions.OVERSEE_DIVISION if resolved.standalone else resolved.name


def inspect_dirty_path(
    git: Runner, worktree: Path, hints: InspectHints | None = None
) -> DirtyItem:
    """Inspect one dirty or unmerged git worktree or checkout for reporting."""
    cfg = InspectHints() if hints is None else hints
    repo = cfg.repo if cfg.repo is not None else _resolve_repo_root(git, worktree)
    branch = cfg.branch or _read_branch(git, worktree)
    porcelain = cfg.status_text
    if porcelain is None:
        res = git(["-C", str(worktree), "status", "--porcelain"])
        porcelain = res.stdout if res.returncode == 0 else "?? <git-status-failed>"
    base = _resolve_base(git, repo, cfg.base)
    unmerged = _count_unmerged(git, repo, branch, base)
    dirty = bool(porcelain.strip())
    ahead = unmerged is not None and unmerged > 0
    reason = cfg.reason or (
        "dirty+unmerged" if dirty and ahead else "dirty" if dirty else "unmerged"
    )
    return DirtyItem(
        division=_resolve_division(repo, cfg.division, cfg.loaded_divisions),
        repo=repo.name or str(repo),
        worktree=str(worktree),
        branch=branch,
        status_summary=dirty_format.summarize_status(porcelain),
        diffstat=_read_diffstat(git, worktree, porcelain),
        unmerged_commits=unmerged,
        reason=reason,
    )
