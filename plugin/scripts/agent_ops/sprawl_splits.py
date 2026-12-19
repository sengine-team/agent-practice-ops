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


def carve_keys(
    name: str,
    roots: tuple[Path, Path],
    charts: tuple[Charters, Charters],
    edges: frozenset[str],
) -> list[str]:
    """Split and consumer keys when a new charter covers only new files in one catch-all."""
    main, tree = charts
    child = tree.get(name, {})
    parents = [p for p in main if sprawl_repo.globs_contained(main[p], child)]
    files = sprawl_repo.existing_files(roots[1], child)
    if not all((child, len(parents) == 1, files)):
        return []
    parent = parents[0]
    allowed = sprawl_repo.str_set(main[parent], "consumers") or set()
    allowed |= {e.partition("->")[0] for e in edges if e.endswith(f"->{name}")}
    siblings = [m for m in tree if m not in main and m != name]
    ok = all(
        (
            tree.get(parent) == main[parent],
            sprawl_repo.files_unchanged(
                *roots, sprawl_repo.existing_files(roots[0], main[parent])
            ),
            not any(
                sprawl_repo.globs_contained(main[parent], tree[m]) for m in siblings
            ),
            not sprawl_repo.existing_files(roots[0], child),
            not any((roots[0] / rel).exists() for rel in files),
            opt_int(child.get("budget_lines")) is not None,
            (sprawl_repo.str_set(child, "consumers") or set()) <= allowed,
        )
    )
    return [f"module.{parent}.split", f"module.{name}.consumers"] if ok else []
