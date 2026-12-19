"""Turn verified Sprawl grants into the approval lines a checkout still needs."""

from __future__ import annotations

import itertools
import json
from typing import TYPE_CHECKING

from agent_ops import sprawl_repo
from agent_ops.jsontypes import is_list
from agent_ops.sprawl_delegations import (
    added_edges_bounded,
    baseline_edges,
    max_accepted,
)
from agent_ops.sprawl_scopes import ACCEPTED_CAP, CAPABILITIES, budget_keys, opt_int

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.sprawl_repo import Charters

_MIN_SPLIT_MODS = 2


def _widens_only(
    main: Charters, tree: Charters, key: tuple[str, str], extras: set[str]
) -> bool:
    """Check that the restricted field has pending grants and covered additions."""
    before = sprawl_repo.str_set(main.get(key[0]), key[1])
    after = sprawl_repo.str_set(tree.get(key[0]), key[1])
    if before is None or after is None:
        return False
    return all((bool(extras - before), after - before <= extras))


def edge_lines(
    targets: Sequence[str], roots: tuple[Path, Path], division: str
) -> tuple[str, ...]:
    """Export one division's verified edges together."""
    charts = sprawl_repo.charters(roots[0]), sprawl_repo.charters(roots[1])
    fields: dict[tuple[str, str], set[str]] = {}
    idents: set[str] = set()
    residuals: set[str] = set()
    for target in targets:
        source, _, dest = target.partition("->")
        fields.setdefault((source, "may_import"), set()).add(dest)
        fields.setdefault((dest, "consumers"), set()).add(source)
        # A split can widen a public-import exemption without changing either allowlist.
        residuals.add(f"charter-import:residual:{json.dumps([source, dest])}")
        main_paths = sprawl_repo.module_files(roots[0], charts[0].get(dest, {}))
        tree_paths = sprawl_repo.module_files(roots[1], charts[1].get(dest, {}))
        idents.update(f"{source} -> {dest} : {p}" for p in main_paths | tree_paths)
    keys = [
        f"module.{name}.{field}"
        for (name, field), extras in fields.items()
        if _widens_only(*charts, (name, field), extras)
    ]
    keys.extend(sorted(residuals))
    idents -= baseline_edges(roots[0])
    keys.extend(f"baseline:edges/{ident}" for ident in sorted(idents))
    return tuple(f"limit-weakening:{key}={division}" for key in keys)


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


def _carve_keys(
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


def _new_module_keys(
    target: str,
    roots: tuple[Path, Path],
    charts: tuple[Charters, Charters],
    edges: frozenset[str] = frozenset(),
) -> list[str]:
    main, tree = charts
    if "->" not in target:
        ok = all((target not in main, sprawl_repo.external_clean(main, tree, target)))
        return (
            [
                f"module.{target}.budget_lines",
                *_carve_keys(target, roots, charts, edges),
            ]
            if ok
            else []
        )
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
    before_files = sprawl_repo.existing_files(roots[0], main[mod])
    ok = all(
        (
            cap in CAPABILITIES,
            sprawl_repo.existing_files(roots[1], tree[mod]) == before_files,
            sprawl_repo.files_unchanged(roots[0], roots[1], before_files),
            _widens_only(main, tree, (mod, "capabilities"), {cap}),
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
    ok = _widens_only(charts[0], charts[1], (mod, "external"), {pkg})
    return [f"module.{mod}.external"] if ok else []


_KEY_BUILDERS = {
    "limit-weakening": budget_keys,
    "new-module": _new_module_keys,
    "capability": _capability_keys,
    "accepted-cap": _accepted_cap_keys,
    "external-dep": _external_dep_keys,
}


def sprawl_lines(
    grant: str, repo: Path, checkout: Path, edges: frozenset[str] = frozenset()
) -> tuple[str, ...]:
    """The Sprawl lines a verified grant still needs; ``edges`` are its division's edge grants."""
    scope, _, division = grant.rpartition("=")
    kind, _, target = scope.partition(":")
    if kind == "edge":
        return edge_lines((target,), (repo, checkout), division)
    builder = _KEY_BUILDERS.get(kind)
    if builder is None:
        return (grant,)
    charts = sprawl_repo.charters(repo), sprawl_repo.charters(checkout)
    roots = (repo, checkout)
    keys = (
        _new_module_keys(target, roots, charts, edges)
        if kind == "new-module"
        else builder(target, roots, charts)
    )
    return tuple(f"limit-weakening:{key}={division}" for key in keys)
