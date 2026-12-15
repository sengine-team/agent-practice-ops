"""Scan division repositories for newly landed ready plans under ``docs/plans/``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.commands import Runner, make_runner

if TYPE_CHECKING:
    from pathlib import Path

_TERMINAL_STATUS = frozenset(
    {
        "done",
        "implemented",
        "completed",
        "superseded",
        "retired",
        "archived",
        "abandoned",
        "blocked",
        "deferred",
        "obsolete",
    }
)


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def is_ready_plan(path: Path) -> bool:
    """Return True when a plan file is readable and not marked terminal or blocked."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[:25]
    except (OSError, UnicodeError):
        return False
    if not lines or lines[0].strip() != "---":
        return True
    end = next(
        (i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---"), len(lines)
    )
    pairs = (ln.partition(":") for ln in lines[1:end])
    meta = {
        k.strip().lower(): v.strip().strip("'\"").lower() for k, sep, v in pairs if sep
    }
    return meta.get("status", "") not in _TERMINAL_STATUS and meta.get("kind", "") in (
        "",
        "plan",
    )


def _log_plans(repo: Path, since_s: int, runner: Runner) -> dict[str, float]:
    args = [
        "-C",
        str(repo),
        "log",
        f"--since=@{since_s}",
        "--diff-filter=AM",
        "--format=::%ct",
        "--name-only",
        "--",
        "docs/plans",
    ]
    res = runner(args)
    found, stamp = dict[str, float](), 0.0
    for line in (
        raw.strip() for raw in (res.stdout if res.returncode == 0 else "").splitlines()
    ):
        if line.startswith("::") and line[2:].isdigit():
            stamp = float(line[2:])
        elif line.endswith(".md"):
            found[line] = max(found.get(line, 0.0), stamp)
    return found


def _status_plans(repo: Path, runner: Runner) -> dict[str, float]:
    res = runner(
        ["-C", str(repo), "status", "--porcelain", "-uall", "--", "docs/plans"]
    )
    raw_lines = res.stdout.splitlines() if res.returncode == 0 else []
    rels = [
        ln[3:].strip().strip('"').split(" -> ", 1)[-1].strip('"')
        for ln in raw_lines
        if len(ln) > 3 and "D" not in ln[:2]
    ]
    return {
        rel: ts
        for rel in rels
        if rel.endswith(".md") and (ts := _mtime(repo / rel)) is not None
    }


def _candidate_plans(repo: Path, since_s: int, git: Runner | None) -> dict[str, float]:
    plans_dir = repo / "docs" / "plans"
    if not (repo / ".git").exists():
        return {
            f"docs/plans/{p.name}": ts
            for p in plans_dir.glob("*.md")
            if (ts := _mtime(p)) is not None
        }
    runner = make_runner("git", seconds=5.0) if git is None else git
    found = _log_plans(repo, since_s, runner)
    for rel, ts in _status_plans(repo, runner).items():
        found[rel] = max(found.get(rel, 0.0), ts)
    return found


def recent_plans(
    repo: Path,
    moment: float,
    window: tuple[float, float],
    latest_activity: float,
    git: Runner | None = None,
) -> list[str]:
    """Return labels for newly landed ready plans in ``repo`` with no newer activity."""
    if not (repo / "docs" / "plans").is_dir():
        return []
    grace_s, window_s = window
    candidates = _candidate_plans(repo, int(moment - window_s), git)
    return [
        f"plan {repo.name}/{rel}"
        for rel, ts in sorted(candidates.items())
        if grace_s <= moment - ts <= window_s
        and latest_activity <= ts
        and (path := repo / rel).is_file()
        and is_ready_plan(path)
    ]
