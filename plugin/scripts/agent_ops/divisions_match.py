"""Repo-to-division matching (path, local prefix, glob, remote prefix) and hierarchy."""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.divisions import Division
from agent_ops.divisions_git import origin_url

if TYPE_CHECKING:
    from collections.abc import Mapping

_PROJECTS_ROOT = Path("/mnt/work/projects")


def _best_prefix_match(
    value: str, candidates: Mapping[str, tuple[str, ...]]
) -> str | None:
    best_name: str | None = None
    best_len = 0
    for name, prefixes in candidates.items():
        for prefix in prefixes:
            if value.startswith(prefix) and len(prefix) > best_len:
                best_name = name
                best_len = len(prefix)
    return best_name


def _match_explicit(
    resolved: Path, divisions: Mapping[str, Division]
) -> Division | None:
    for div in divisions.values():
        if any(repo.resolve() == resolved for repo in div.repos):
            return div
    return None


def _match_glob(resolved: Path, divisions: Mapping[str, Division]) -> Division | None:
    as_str = str(resolved)
    for div in divisions.values():
        if any(
            fnmatch.fnmatch(as_str, str(Path(p).expanduser())) for p in div.repo_globs
        ):
            return div
    return None


def match_local_division(
    repo: Path, divisions: Mapping[str, Division]
) -> Division | None:
    """Match configured local repo paths, prefixes, or globs without git."""
    resolved = repo.resolve()
    explicit = _match_explicit(resolved, divisions)
    if explicit is not None:
        return explicit
    if resolved.name == "pd-png-optimizer":
        divisions = {name: div for name, div in divisions.items() if name != "pdomain"}
    by_prefix = _best_prefix_match(
        resolved.name, {name: div.repo_prefixes for name, div in divisions.items()}
    )
    if by_prefix is not None:
        return divisions[by_prefix]
    return _match_glob(resolved, divisions)


def resolve_division(repo: Path, divisions: Mapping[str, Division]) -> Division:
    """Resolve ``repo`` to its configured division or a standalone fallback."""
    resolved = repo.resolve()
    local = match_local_division(resolved, divisions)
    if local is not None:
        return local
    remote = origin_url(resolved)
    if remote:
        normalized = remote.removesuffix(".git")
        for div in divisions.values():
            if any(url.removesuffix(".git") == normalized for url in div.remotes):
                return div
        by_remote = _best_prefix_match(
            remote, {name: div.remote_prefixes for name, div in divisions.items()}
        )
        if by_remote is not None:
            return divisions[by_remote]
    return Division(
        name=resolved.name,
        cwd=resolved,
        repos=(resolved,),
        standalone=True,
    )


def division_tag_from_label(label: str) -> str:
    """Return ``<short>`` for ``<short>:ovr`` or legacy ``ovr:<short>``, else empty."""
    if label.endswith(":ovr") and len(label) > 4:
        return label[:-4]
    if label.startswith("ovr:") and len(label) > 4:
        return label[4:]
    return ""


def child_divisions(
    name: str, divisions: Mapping[str, Division]
) -> tuple[Division, ...]:
    """Return direct child divisions whose ``parent`` is ``name``."""
    return tuple(div for div in divisions.values() if div.parent == name)


def descendant_names(name: str, divisions: Mapping[str, Division]) -> tuple[str, ...]:
    """Return ``name`` followed by all descendant division names (cycle-safe)."""
    seen: list[str] = [name]
    queue = [name]
    while queue:
        current = queue.pop(0)
        for child in child_divisions(current, divisions):
            if child.name not in seen:
                seen.append(child.name)
                queue.append(child.name)
    return tuple(seen)


def _explicit_scope_repos(
    scope: set[str], divisions: Mapping[str, Division]
) -> set[Path]:
    found: set[Path] = set()
    for name in scope.intersection(divisions):
        for repo in divisions[name].repos:
            resolved = repo.resolve()
            if (resolved / ".git").exists():
                found.add(resolved)
    return found


def division_repos(
    div: Division,
    divisions: Mapping[str, Division],
    *,
    search_root: Path = _PROJECTS_ROOT,
) -> tuple[Path, ...]:
    """Return git repos matched by ``div`` (and its child divisions)."""
    scope = set(descendant_names(div.name, divisions))
    found = _explicit_scope_repos(scope, divisions)
    if not search_root.is_dir():
        return tuple(sorted(found))
    for entry in sorted(search_root.iterdir()):
        if not entry.is_dir() or not (entry / ".git").exists():
            continue
        matched = resolve_division(entry, divisions)
        if not matched.standalone and matched.name in scope:
            found.add(entry.resolve())
    return tuple(sorted(found))
