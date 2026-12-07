"""Human-readable run titles and project derivation from run records."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_runs.declare import Run

MAX_TITLE = 50
_CLAUSE_BREAKS = (". ", "; ", ": ", " — ", " - ", ", ")


def derive_title(goal: str, *, project: str = "", source: str = "declared") -> str:
    """Short human-readable run title derived from ``goal`` or project/source."""
    cleaned = " ".join(goal.split()).replace('"', "'")
    if not cleaned:
        return _fallback_title(project, source)
    if len(cleaned) <= MAX_TITLE:
        return cleaned
    window = cleaned[: MAX_TITLE + 1]
    cuts = [pos for sep in _CLAUSE_BREAKS if (pos := window.rfind(sep)) >= 18]
    if cuts:
        return cleaned[: max(cuts)].rstrip(" ,;:-—")
    space = cleaned[:MAX_TITLE].rfind(" ")
    prefix = cleaned[:space] if space >= 16 else cleaned[: MAX_TITLE - 1]
    return f"{prefix.rstrip(' ,;:-—')}…"


def _fallback_title(project: str, source: str) -> str:
    if project and source != "declared":
        return f"{project} {source}"
    if project:
        return f"{project} run"
    return f"{source} run" if source != "declared" else "Untitled run"


def run_repo(run: Run) -> str:
    """Primary repository path recorded on ``run``, or empty."""
    return run.units_repo or (run.repos[0] if run.repos else "")


def run_project(run: Run) -> str:
    """Short project name derived from ``run``'s repository path, or empty."""
    repo = run_repo(run)
    return Path(repo).name if repo else ""


def run_title(run: Run) -> str:
    """Display title for ``run``: explicit title, else derived from goal/repo."""
    explicit = " ".join(run.title.split()).replace('"', "'")
    return explicit or derive_title(
        run.goal, project=run_project(run), source=run.source
    )
