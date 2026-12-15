"""Read a repository's Sprawl charters, module files and baseline edges safely."""

from __future__ import annotations

import itertools
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from agent_ops.jsontypes import is_list
from agent_ops.sprawl_delegations import is_table, read_toml
from agent_ops.sprawl_scopes import opt_int

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_PATH = re.compile(r"[A-Za-z0-9_.+@-]+(?:/[A-Za-z0-9_.+@-]+)*")
_GLOB = re.compile(r"[A-Za-z0-9_.+@*?\[\]-]+(?:/[A-Za-z0-9_.+@*?\[\]-]+)*")
_META = frozenset("*?[")

type Charters = Mapping[str, Mapping[str, object]]


def charters(root: Path) -> dict[str, dict[str, object]]:
    """Each [[module]] table in ``root``'s Sprawl config, by module name."""
    loaded = read_toml(root / "agent-practice-sprawl.toml")
    raw = (loaded or {}).get("module")
    entries = raw if is_list(raw) else ()
    return {
        name: item
        for item in filter(is_table, entries)
        if isinstance(name := item.get("name"), str)
    }


def _safe(path: str) -> bool:
    return _PATH.fullmatch(path) is not None and ".." not in path.split("/")


def _matches_one(root: Path, pattern: str, *, include_pattern: bool) -> set[str]:
    if not _GLOB.fullmatch(pattern) or ".." in pattern.split("/"):
        return set()
    try:
        found = list(root.glob(pattern))
    except (OSError, ValueError, NotImplementedError):
        found = []
    chosen = found if include_pattern else list(filter(Path.is_file, found))
    hits = [p.relative_to(root).as_posix() for p in chosen]
    return set(filter(_safe, [pattern, *hits])) if include_pattern else set(hits)


def _glob_hits(root: Path, patterns: object, *, include_pattern: bool) -> set[str]:
    if not is_list(patterns):
        return set()
    groups = (
        _matches_one(root, p, include_pattern=include_pattern)
        for p in patterns
        if isinstance(p, str)
    )
    return set(itertools.chain.from_iterable(groups))


def module_files(root: Path, table: Mapping[str, object]) -> set[str]:
    """The safe relative file paths a [[module]] table's ``paths`` cover under ``root``."""
    return _glob_hits(root, table.get("paths"), include_pattern=True)


def existing_files(root: Path, table: Mapping[str, object]) -> set[str]:
    """Actual files on disk under ``root`` matched by a module's ``paths`` and ``tests``."""
    return _glob_hits(root, table.get("paths"), include_pattern=False) | _glob_hits(
        root, table.get("tests"), include_pattern=False
    )


def _nonblank(path: Path) -> int:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    return sum(map(bool, map(str.strip, text.splitlines())))


def module_size(root: Path, table: Mapping[str, object]) -> int:
    """Greater of declared ``budget_lines`` and measured nonblank lines on disk."""
    budget = opt_int(table.get("budget_lines")) or 0
    return max(
        budget, sum(map(_nonblank, (root / rel for rel in existing_files(root, table))))
    )


def _same_bytes(left: Path, right: Path) -> bool:
    try:
        return left.read_bytes() == right.read_bytes()
    except OSError:
        return False


def files_unchanged(main: Path, tree: Path, rels: Iterable[str]) -> bool:
    """Whether every relative file exists in both trees with identical bytes."""
    return all(_same_bytes(main / rel, tree / rel) for rel in rels)


def str_set(table: Mapping[str, object] | None, field: str) -> set[str] | None:
    """Return a module charter's list-of-strings field as a set, or None if unset."""
    value = (table or {}).get(field)
    if not is_list(value):
        return None
    return {v for v in value if isinstance(v, str)}


def external_clean(main: Charters, tree: Charters, name: str) -> bool:
    """Whether a new module's ``external`` field adds no unvetted third-party deps."""
    if name not in tree:
        return True
    tbl = tree[name]
    restricts = any(str_set(item, "external") is not None for item in main.values())
    unrestricted = all(("external" not in tbl, not restricts))
    return any((tbl.get("external") == [], unrestricted))


def _glob_covered(child: str, parent: str) -> bool:
    if ".." in PurePosixPath(child).parts or ".." in PurePosixPath(parent).parts:
        return False
    prefix = parent[:-2]
    recursive = parent.endswith("/**") and child.startswith(prefix)
    direct = not (_META & set(child)) and PurePosixPath(child).full_match(parent)
    return any(
        (
            child == parent,
            parent == "**",
            recursive and len(child) > len(prefix),
            direct,
        )
    )


def globs_contained(
    parent_tbl: Mapping[str, object], child_tbl: Mapping[str, object]
) -> bool:
    """Whether every path and test glob of ``child_tbl`` stays inside ``parent_tbl``."""
    for field in ("paths", "tests"):
        parent_globs = str_set(parent_tbl, field) or set()
        child_globs = str_set(child_tbl, field) or set()
        if not all(
            any(_glob_covered(g, pg) for pg in parent_globs) for g in child_globs
        ):
            return False
    return True
