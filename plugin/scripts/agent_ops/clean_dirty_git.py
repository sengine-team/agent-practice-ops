"""Read-only git snapshot helpers for dirty worker panes being closed."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from agent_ops.commands import Runner


class DirtySnapshot(NamedTuple):
    """Read-only git status and diffstat for one dirty repository or worktree."""

    cwd: str
    repo: str
    branch: str
    status_short: str
    diffstat: str


def _cap(text: str, limit: int = 20) -> str:
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    tail = [f"... (+{len(lines) - limit} more)"] if len(lines) > limit else []
    return "\n".join((*lines[:limit], *tail))


_BASE = ("--no-optional-locks", "-c", "color.ui=never")


def _git(git: Runner, cwd: str, *args: str) -> str:
    res = git([*_BASE, "-C", cwd, *args])
    return res.stdout.strip() if res.returncode == 0 else ""


def _status(git: Runner, cwd: str, path: Path) -> str:
    res = git([*_BASE, "-C", cwd, "status", "--short", "--untracked-files=no"])
    if res.returncode == 0:
        return _cap(res.stdout) if res.stdout.strip() else ""
    r = path.resolve()
    in_repo = any((p / ".git").exists() for p in (r, *r.parents))
    return "(git status failed)" if in_repo else ""


def dirty_cwd_snapshot(
    git: Runner, cwd: str, fallback: str = ""
) -> DirtySnapshot | None:
    """Return a read-only git snapshot when ``cwd`` has uncommitted tracked changes."""
    path = Path(cwd)
    if not cwd or not path.is_dir() or not (status := _status(git, cwd, path)):
        return None
    top = str(Path(_git(git, cwd, "rev-parse", "--show-toplevel") or path).resolve())
    common = (path / (_git(git, cwd, "rev-parse", "--git-common-dir") or ".")).resolve()
    parent = str(common.parent) if common.name == ".git" else ""
    repo = parent if parent and parent != top else (fallback or parent or top)
    br = (
        _git(git, cwd, "symbolic-ref", "--short", "-q", "HEAD")
        or _git(git, cwd, "rev-parse", "--short", "HEAD")
        or "unknown"
    )
    diff = _git(git, cwd, "diff", "--stat", "HEAD") or _git(
        git, cwd, "diff", "--cached", "--stat"
    )
    return DirtySnapshot(top, repo, br, status, _cap(diff) or "(no diffstat)")
