"""Read a repository's Sprawl charters, module files and baseline edges safely."""

from __future__ import annotations

import functools
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from agent_ops.jsontypes import is_list
from agent_ops.sprawl_delegations import is_table, read_toml
from agent_ops.sprawl_scopes import opt_int

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_NO_UP = r"(?!(?:.*/)?\.\.(?:/|$))"
_PATH = re.compile(_NO_UP + r"[A-Za-z0-9_.+@-]+(?:/[A-Za-z0-9_.+@-]+)*")
_GLOB = re.compile(_NO_UP + r"[A-Za-z0-9_.+@*?\[\]-]+(?:/[A-Za-z0-9_.+@*?\[\]-]+)*")
_UP = re.compile(r"(?:.*/)?\.\.(?:/.*)?", re.DOTALL)
_META = frozenset("*?[")
_EDGE_SUFFIXES = frozenset({".py", ".ts", ".tsx"})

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
    return _PATH.fullmatch(path) is not None


def _field(table: Mapping[str, object] | None, field: str) -> set[str]:
    return str_set(table, field) or set()


def _matches_one(root: Path, pattern: str) -> set[str]:
    if not _GLOB.fullmatch(pattern):
        return set()
    try:
        found = list(root.glob(pattern))
    except (OSError, ValueError, NotImplementedError):
        found = []
    return {p.relative_to(root).as_posix() for p in filter(Path.is_file, found)}


def _glob_hits(root: Path, patterns: Iterable[str]) -> set[str]:
    return set[str]().union(*map(functools.partial(_matches_one, root), patterns))


def _growth_globs(root: Path) -> set[str]:
    growth = (read_toml(root / "agent-practice-sprawl.toml") or {}).get("growth")
    table = growth if is_table(growth) else None
    return _field(table, "generated") | _field(table, "vendor")


def _absent_literal(root: Path, pattern: str) -> bool:
    return not (_META & set(pattern) or (root / pattern).exists())


def _edge_source(skipped: set[str], rel: str) -> bool:
    posix = PurePosixPath(rel)
    return all(
        (
            _safe(rel),
            posix.suffix in _EDGE_SUFFIXES,
            "__pycache__" not in posix.parts,
            not any(map(posix.full_match, skipped)),
        )
    )


def edge_source_files(root: Path, table: Mapping[str, object]) -> set[str]:
    """The source files a [[module]] table's ``paths`` give the import graph.

    Keeps ``.py``, ``.ts`` and ``.tsx`` files outside ``__pycache__`` and the
    repository's [growth] generated and vendor globs. A literal path with a
    source suffix stays even when missing, so a file deleted in one tree still
    names its edge from the other.
    """
    patterns = _field(table, "paths")
    missing = filter(functools.partial(_absent_literal, root), patterns)
    named = _glob_hits(root, patterns).union(missing)
    return set(filter(functools.partial(_edge_source, _growth_globs(root)), named))


def existing_files(root: Path, table: Mapping[str, object]) -> set[str]:
    """Actual files on disk under ``root`` matched by a module's ``paths`` and ``tests``."""
    return _glob_hits(root, _field(table, "paths") | _field(table, "tests"))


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
    if any(map(_UP.fullmatch, (child, parent))):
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
    return all(
        all(
            any(_glob_covered(g, pg) for pg in _field(parent_tbl, field))
            for g in _field(child_tbl, field)
        )
        for field in ("paths", "tests")
    )
