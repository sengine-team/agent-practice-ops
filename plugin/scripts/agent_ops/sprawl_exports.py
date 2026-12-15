"""Turn verified Sprawl grants into the approval lines a checkout still needs."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

from agent_ops.jsontypes import is_list
from agent_ops.sprawl_delegations import (
    added_edges_bounded,
    baseline_edges,
    max_accepted,
)
from agent_ops.sprawl_repo import (
    charters,
    existing_files,
    external_clean,
    files_unchanged,
    globs_contained,
    module_files,
    module_size,
    str_set,
)
from agent_ops.sprawl_scopes import (
    ACCEPTED_CAP,
    BUDGET,
    CAPABILITIES,
    opt_int,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.sprawl_repo import Charters

_MIN_SPLIT_MODS = 2


def _widens_only(
    main: Charters, tree: Charters, key: tuple[str, str], extra: str
) -> bool:
    """Whether ``key`` = (module, list) is restricted, lacks ``extra``, and only gains it."""
    before = str_set(main.get(key[0]), key[1])
    after = str_set(tree.get(key[0]), key[1])
    return (
        before is not None
        and after is not None
        and all((extra not in before, after - before <= {extra}))
    )


def _budget_keys(
    target: str, _roots: tuple[Path, Path], charts: tuple[Charters, Charters]
) -> list[str]:
    match = BUDGET.fullmatch(target)
    if match is None:
        return []
    name, cap = match[1], int(match[2])
    before = opt_int(charts[0].get(name, {}).get("budget_lines"))
    after = opt_int(charts[1].get(name, {}).get("budget_lines"))
    within = (
        before is not None and after is not None and all((before < cap, after <= cap))
    )
    return [f"module.{name}.budget_lines"] if within else []


def _edge_keys(
    target: str, roots: tuple[Path, Path], charts: tuple[Charters, Charters]
) -> list[str]:
    source, _, dest = target.partition("->")
    main, tree = charts
    keys = [
        f"module.{name}.{field}"
        for name, field, extra in (
            (source, "may_import", dest),
            (dest, "consumers", source),
        )
        if _widens_only(main, tree, (name, field), extra)
    ]
    files = set(
        itertools.chain.from_iterable(
            module_files(root, chart.get(dest, {}))
            for root, chart in zip(roots, charts, strict=True)
        )
    )
    idents = {f"{source} -> {dest} : {path}" for path in files} - baseline_edges(
        roots[0]
    )
    return keys + [f"baseline:edges/{ident}" for ident in sorted(idents)]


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
        parent_vals, child_vals = str_set(parent_tbl, field), str_set(child_tbl, field)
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
        is_list(child_exc)
        and is_list(parent_exc)
        and all(item in parent_exc for item in child_exc)
    )


def _split_tree_clean(
    roots: tuple[Path, Path],
    names: tuple[str, str],
    charts: tuple[Charters, Charters],
) -> bool:
    parent_tbl, child_tbl = charts[0][names[0]], charts[1][names[1]]
    parent_files = existing_files(roots[0], parent_tbl)
    tree_by_mod = {m: existing_files(roots[1], t) for m, t in charts[1].items()}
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
            globs_contained(parent_tbl, child_tbl),
            _charter_contained(parent_tbl, child_tbl, split_mods),
            sum(budgets) <= module_size(roots[0], parent_tbl),
            files_unchanged(roots[0], roots[1], parent_files),
        )
    )


def _new_module_keys(
    target: str, roots: tuple[Path, Path], charts: tuple[Charters, Charters]
) -> list[str]:
    main, tree = charts
    if "->" not in target:
        ok = all((target not in main, external_clean(main, tree, target)))
        return [f"module.{target}.budget_lines"] if ok else []
    parent, _, child = target.partition("->")
    if any((parent not in main, child in main)):
        return []
    ok = child not in tree or _split_tree_clean(roots, (parent, child), charts)
    return [f"module.{child}.budget_lines", f"module.{parent}.split"] if ok else []


def _capability_keys(
    target: str, roots: tuple[Path, Path], charts: tuple[Charters, Charters]
) -> list[str]:
    mod, _, cap = target.partition("->")
    main, tree = charts
    if any((mod not in main, mod not in tree)):
        return []
    before_files = existing_files(roots[0], main[mod])
    ok = all(
        (
            cap in CAPABILITIES,
            existing_files(roots[1], tree[mod]) == before_files,
            files_unchanged(roots[0], roots[1], before_files),
            _widens_only(main, tree, (mod, "capabilities"), cap),
        )
    )
    return [f"module.{mod}.capabilities"] if ok else []


def _accepted_cap_keys(
    target: str, roots: tuple[Path, Path], _charts: tuple[Charters, Charters]
) -> list[str]:
    match = ACCEPTED_CAP.fullmatch(target)
    cap = 0 if match is None else int(match[1])
    before, after = max_accepted(roots[0]), max_accepted(roots[1])
    if before is None or after is None:
        return []
    ok = all((before < cap, after <= cap, added_edges_bounded(roots[0], roots[1])))
    return ["guardrails.max_accepted"] if ok else []


def _external_dep_keys(
    target: str, _roots: tuple[Path, Path], charts: tuple[Charters, Charters]
) -> list[str]:
    mod, _, pkg = target.partition("->")
    ok = _widens_only(charts[0], charts[1], (mod, "external"), pkg)
    return [f"module.{mod}.external"] if ok else []


type _KeyBuilder = Callable[
    [str, tuple[Path, Path], tuple[Charters, Charters]], list[str]
]
_KEY_BUILDERS: dict[str, _KeyBuilder] = {
    "limit-weakening": _budget_keys,
    "edge": _edge_keys,
    "new-module": _new_module_keys,
    "capability": _capability_keys,
    "accepted-cap": _accepted_cap_keys,
    "external-dep": _external_dep_keys,
}


def sprawl_lines(grant: str, repo: Path, checkout: Path) -> tuple[str, ...]:
    """The Sprawl lines a verified ``scope=division`` grant still needs to export.

    Each line lapses once the main checkout already holds the change, and only
    while the checkout makes no other change to that limit.
    """
    scope, _, division = grant.rpartition("=")
    kind, _, target = scope.partition(":")
    builder = _KEY_BUILDERS.get(kind)
    if builder is None:
        return (grant,)
    charts: tuple[Charters, Charters] = (
        ({}, {}) if kind == "accepted-cap" else (charters(repo), charters(checkout))
    )
    keys = builder(target, (repo, checkout), charts)
    return tuple(f"limit-weakening:{key}={division}" for key in keys)
