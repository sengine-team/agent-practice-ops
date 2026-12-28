"""Turn verified Sprawl grants into the approval lines a checkout still needs."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import sprawl_repo
from agent_ops.sprawl_delegations import (
    added_edges_bounded,
    baseline_edges,
    max_accepted,
)
from agent_ops.sprawl_digests import digest_keys, is_digest
from agent_ops.sprawl_scopes import ACCEPTED_CAP, CAPABILITIES, budget_keys
from agent_ops.sprawl_splits import carve_keys, split_tree_clean

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.sprawl_repo import Charters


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
        if not {source, dest} <= charts[1].keys():
            continue
        fields.setdefault((source, "may_import"), set()).add(dest)
        fields.setdefault((dest, "consumers"), set()).add(source)
        # A split can widen a public-import exemption without changing either allowlist.
        residuals.add(f"charter-import:residual:{json.dumps([source, dest])}")
        main_paths = sprawl_repo.edge_source_files(roots[0], charts[0].get(dest, {}))
        tree_paths = sprawl_repo.edge_source_files(roots[1], charts[1].get(dest, {}))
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
                *carve_keys(target, roots, charts, edges),
            ]
            if ok
            else []
        )
    parent, _, child = target.partition("->")
    if any((parent not in main, child in main)):
        return []
    if child not in tree or split_tree_clean(roots, (parent, child), charts):
        return [f"module.{child}.budget_lines", f"module.{parent}.split"]
    # A child made only of new files carves its parent the way an unnamed new module does.
    carved = carve_keys(child, roots, charts, edges)
    return carved if f"module.{parent}.split" in carved else []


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


def _limit_weakening_keys(
    target: str, roots: tuple[Path, Path], charts: tuple[Charters, Charters]
) -> list[str]:
    if is_digest(target):
        return digest_keys(target, roots, charts)
    return budget_keys(target, roots, charts)


_KEY_BUILDERS = {
    "limit-weakening": _limit_weakening_keys,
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
    if kind == "exact":
        return ()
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


def grant_lines(grants: set[str], main: Path, tree: Path) -> set[str]:
    """Every line verified grants export; edge grants also back new-module consumers."""
    edges: dict[str, list[str]] = {}
    for grant in (g for g in grants if g.startswith("edge:")):
        target, _, division = grant.removeprefix("edge:").rpartition("=")
        edges.setdefault(division, []).append(target)
    lines: set[str] = set()
    for grant in (g for g in grants if not g.startswith("edge:")):
        owned = frozenset(edges.get(grant.rpartition("=")[2], ()))
        lines.update(sprawl_lines(grant, main, tree, owned))
    for division, targets in edges.items():
        lines.update(edge_lines(targets, (main, tree), division))
    return lines
