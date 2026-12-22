"""Check that a new Sprawl charter splits an existing module cleanly."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import sprawl_repo
from agent_ops.sprawl_scopes import opt_int

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.sprawl_repo import Charters

_MIN_SPLIT_MODS = 2


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _charter_contained(
    parent_tbl: Mapping[str, object],
    child_tbl: Mapping[str, object],
    siblings: set[str],
) -> bool:
    for field, extra in (
        ("capabilities", set[str]()),
        ("external", set[str]()),
        ("public", set[str]()),
        ("may_import", siblings),
        ("consumers", siblings),
    ):
        parent_vals, child_vals = (
            sprawl_repo.str_set(parent_tbl, field),
            sprawl_repo.str_set(child_tbl, field),
        )
        if parent_vals is None:
            if all((field == "external", bool(child_vals))):
                return False
            continue
        if child_vals is None or not child_vals <= (parent_vals | extra):
            return False
    child_exc, parent_exc = child_tbl.get("exceptions"), parent_tbl.get("exceptions")
    if not child_exc:
        return True
    return (
        _is_list(child_exc)
        and _is_list(parent_exc)
        and all(item in parent_exc for item in child_exc)
    )


def split_tree_clean(
    roots: tuple[Path, Path],
    names: tuple[str, str],
    charts: tuple[Charters, Charters],
) -> bool:
    parent_tbl, child_tbl = charts[0][names[0]], charts[1][names[1]]
    parent_files = sprawl_repo.existing_files(roots[0], parent_tbl)
    tree_by_mod = {
        m: sprawl_repo.existing_files(roots[1], t) for m, t in charts[1].items()
    }
    new_mods = {
        m
        for m, files in tree_by_mod.items()
        if all((m not in charts[0], bool(files & parent_files)))
    }
    split_mods = new_mods | ({names[0]} & charts[1].keys())
    covered = set(itertools.chain.from_iterable(tree_by_mod[m] for m in split_mods))
    budgets = filter(
        None, (opt_int(charts[1][m].get("budget_lines")) for m in split_mods)
    )
    return all(
        (
            len(split_mods) >= _MIN_SPLIT_MODS,
            names[1] in split_mods,
            bool(tree_by_mod.get(names[1])),
            covered == parent_files,
            sprawl_repo.globs_contained(parent_tbl, child_tbl),
            _charter_contained(parent_tbl, child_tbl, split_mods),
            sum(budgets) <= sprawl_repo.module_size(roots[0], parent_tbl),
            sprawl_repo.files_unchanged(roots[0], roots[1], parent_files),
        )
    )


def _all_globs(table: Mapping[str, object]) -> dict[str, object]:
    globs = (sprawl_repo.str_set(table, "paths") or set()) | (
        sprawl_repo.str_set(table, "tests") or set()
    )
    return {"paths": sorted(globs)}


def _empty_test_module(name: str, child: Mapping[str, object]) -> bool:
    return all((name.startswith("tests."), child.get("paths") == []))


def _parent_files_stay(roots: tuple[Path, Path], parent: Mapping[str, object]) -> bool:
    """Parent files may change but must stay put; moving one into the child is a split.

    Untracked clutter in the main checkout (caches, virtualenvs, nested worktrees) is skipped.
    """
    for rel in sprawl_repo.existing_files(roots[0], parent):
        parts = rel.split("/")
        clutter = any(p.startswith(".") or p == "__pycache__" for p in parts)
        if (
            not clutter
            and (roots[1] / parts[0]).exists()
            and not (roots[1] / rel).is_file()
        ):
            return False
    return True


def _carve_parent(
    name: str, roots: tuple[Path, Path], charts: tuple[Charters, Charters]
) -> str:
    """The one main module a new charter carves without taking existing files, or ""."""
    main, tree = charts
    child = tree[name]
    inside = _all_globs(child)
    parents = [
        p for p in main if sprawl_repo.globs_contained(_all_globs(main[p]), inside)
    ]
    if len(parents) != 1:
        return ""
    parent = parents[0]
    files = sprawl_repo.existing_files(roots[1], child)
    siblings = [m for m in tree if m not in main and m != name]
    ok = all(
        (
            bool(files) or _empty_test_module(name, child),
            tree.get(parent) == main[parent],
            _parent_files_stay(roots, main[parent]),
            not any(
                sprawl_repo.globs_contained(
                    _all_globs(main[parent]), _all_globs(tree[m])
                )
                for m in siblings
            ),
            not sprawl_repo.existing_files(roots[0], child),
            not any((roots[0] / rel).exists() for rel in files),
            opt_int(child.get("budget_lines")) is not None,
        )
    )
    return parent if ok else ""


def carve_keys(
    name: str,
    roots: tuple[Path, Path],
    charts: tuple[Charters, Charters],
    edges: frozenset[str],
) -> list[str]:
    """Split and consumer keys when a new charter covers only new files in one catch-all."""
    main, tree = charts
    if name not in tree or not (parent := _carve_parent(name, roots, charts)):
        return []
    child = tree[name]
    allowed = sprawl_repo.str_set(main[parent], "consumers") or set()
    allowed |= {e.partition("->")[0] for e in edges if e.endswith(f"->{name}")}
    consumers = sprawl_repo.str_set(child, "consumers") or set()
    empty = not sprawl_repo.existing_files(roots[1], child)
    return [
        f"module.{parent}.split",
        *([f"module.{name}.consumers"] if consumers and consumers <= allowed else []),
        *([f"module.{name}.paths"] if empty else []),
    ]
