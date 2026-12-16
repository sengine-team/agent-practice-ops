"""Read lockfiles, watched updates, and OSV advisories into the draft."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .core import Finding as CoreFinding
from .core import advisory_findings, coverage_gaps, dependency_update
from .http import SourceError
from .locks import ParsedLocks, parse_locks
from .registries import version_order

if TYPE_CHECKING:
    from .draft import Draft

_PARSE_GAPS = frozenset(
    {"cargo:unreadable", "cargo:malformed", "uv:unreadable", "uv:malformed"}
)


def check_locks(draft: Draft) -> None:
    """Refresh lock coverage, updates, and advisories from the resolved SHA."""
    if not draft.config.lockfiles:
        return
    parsed = _read_locks(draft)
    if parsed is None:
        return
    if any(gap in _PARSE_GAPS for gap in parsed.gaps):
        _hold_dependencies(draft)
        return
    draft.drop(lambda row: row.kind == "coverage-gap")
    draft.add(coverage_gaps(parsed.gaps))
    draft.mark_ok("locks", {"files": list(draft.config.lockfiles)})
    _updates(draft, parsed)
    _advisories(draft, parsed)


def _read_locks(draft: Draft) -> ParsedLocks | None:
    if draft.sha is None:
        _hold_dependencies(draft)
        return None
    try:
        files = {
            path: draft.github.file_text(draft.config.repo, path, draft.sha)
            for path in draft.config.lockfiles
        }
    except SourceError:
        _hold_dependencies(draft)
        return None
    return parse_locks(files)


def _hold_dependencies(draft: Draft) -> None:
    for key in ("locks", "dependencies", "advisories"):
        draft.mark_incomplete(key)


def _updates(draft: Draft, parsed: ParsedLocks) -> None:
    try:
        found = _update_findings(draft, parsed)
    except SourceError:
        draft.mark_incomplete("dependencies")
        return
    draft.drop(lambda row: row.kind == "dependency-update")
    draft.add(found)
    names = [f"{package.ecosystem}:{package.name}" for package in draft.config.updates]
    draft.mark_ok("dependencies", {"packages": names})


def _update_findings(draft: Draft, parsed: ParsedLocks) -> tuple[CoreFinding, ...]:
    found: list[CoreFinding] = []
    for package in draft.config.updates:
        installed = [row.version for row in parsed.locked if row.package == package]
        if not installed:
            continue
        update = dependency_update(
            package,
            installed,
            draft.registries.versions(package),
            version_order,
        )
        if update is not None:
            found.append(update)
    return tuple(found)


def _advisories(draft: Draft, parsed: ParsedLocks) -> None:
    try:
        results = {row: draft.registries.advisories(row) for row in parsed.locked}
        found = advisory_findings(parsed.locked, results)
    except SourceError:
        found = None
    if found is None:
        draft.mark_incomplete("advisories")
        return
    draft.drop(lambda row: row.kind == "advisory")
    draft.add(found)
    draft.mark_ok("advisories", {"coordinates": len(parsed.locked)})
