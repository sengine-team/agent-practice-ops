"""Turn verified Sprawl grants into the approval lines a checkout still needs."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.jsontypes import is_list
from agent_ops.sprawl_repo import baseline_edges, charters, module_files
from agent_ops.sprawl_scopes import BUDGET

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.sprawl_repo import Charters


def _names(table: Mapping[str, object] | None, field: str) -> set[str] | None:
    value = None if table is None else table.get(field)
    return {v for v in value if isinstance(v, str)} if is_list(value) else None


def _widens_only(
    main: Charters, tree: Charters, key: tuple[str, str], extra: str
) -> bool:
    """Whether ``key`` = (module, list) is restricted, lacks ``extra``, and only gains it."""
    before = _names(main.get(key[0]), key[1])
    after = _names(tree.get(key[0]), key[1])
    return (
        before is not None
        and extra not in before
        and after is not None
        and after - before <= {extra}
    )


def _budget(table: Mapping[str, object] | None) -> int | None:
    value = None if table is None else table.get("budget_lines")
    return value if isinstance(value, int) else None


def _budget_keys(target: str, main: Charters, tree: Charters) -> list[str]:
    match = BUDGET.fullmatch(target)
    if match is None:
        return []
    name, cap = match[1], int(match[2])
    before, after = _budget(main.get(name)), _budget(tree.get(name))
    within = before is not None and after is not None and before < cap and after <= cap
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
    files = {
        path
        for root, chart in zip(roots, charts, strict=True)
        if dest in chart
        for path in module_files(root, chart[dest])
    }
    known = baseline_edges(roots[0])
    idents = (f"{source} -> {dest} : {path}" for path in sorted(files))
    return keys + [f"baseline:edges/{ident}" for ident in idents if ident not in known]


def sprawl_lines(grant: str, repo: Path, checkout: Path) -> tuple[str, ...]:
    """The Sprawl lines a verified ``scope=division`` grant still needs to export.

    Each line lapses once the main checkout already holds the change, and only
    while the checkout makes no other change to that limit.
    """
    scope, _, division = grant.rpartition("=")
    kind, _, target = scope.partition(":")
    if kind not in {"limit-weakening", "edge"}:
        return (grant,)
    charts = (charters(repo), charters(checkout))
    keys = (
        _budget_keys(target, *charts)
        if kind == "limit-weakening"
        else _edge_keys(target, (repo, checkout), charts)
    )
    return tuple(f"limit-weakening:{key}={division}" for key in keys)
