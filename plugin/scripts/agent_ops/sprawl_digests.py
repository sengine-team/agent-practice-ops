"""Digest-scoped limit-weakening rules for Sprawl grants."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.sprawl_delegations import baseline_sections, read_toml
from agent_ops.sprawl_scopes import DIGEST, EXTERNAL_DEP_CHECKS

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.sprawl_repo import Charters

DIGEST_CHARTER_CHECKS = "limit-weakening charter-existing-imports=true"
_IMPORT_FIELDS = frozenset({"public", "consumers", "may_import"})


def is_digest(target: str) -> bool:
    """Whether ``target`` is a hex Sprawl finding digest."""
    return DIGEST.fullmatch(target) is not None


def _differing(
    first: Mapping[str, object], second: Mapping[str, object], omit: frozenset[str]
) -> list[str]:
    keys = (first.keys() | second.keys()) - omit
    return sorted(k for k in keys if first.get(k) != second.get(k))


def digest_block_reason(
    roots: tuple[Path, Path], charts: tuple[Charters, Charters]
) -> str:
    """Why ``roots[1]`` gets no digest key, or ``""`` when it gets one.

    Only public/consumers/may_import on existing modules may differ.
    """
    main_toml = read_toml(roots[0] / "agent-practice-sprawl.toml")
    tree_toml = read_toml(roots[1] / "agent-practice-sprawl.toml")
    main_base, tree_base = baseline_sections(roots[0]), baseline_sections(roots[1])
    if main_toml is None or tree_toml is None:
        return "a charter cannot be read"
    if main_base is None or tree_base is None:
        return "a baseline cannot be read"
    changed = _differing(main_toml, tree_toml, frozenset({"module"}))
    if main_base != tree_base:
        changed.append("baseline")
    if moved := sorted(charts[0].keys() ^ charts[1].keys()):
        changed.append(f"modules added or removed ({', '.join(moved)})")
    for name in sorted(charts[0].keys() & charts[1].keys()):
        fields = _differing(charts[0][name], charts[1][name], _IMPORT_FIELDS)
        changed.extend(f"{name}.{field}" for field in fields)
    if not changed:
        return ""
    return (
        "the checkout also changes "
        f"{', '.join(changed)}; only public, consumers and may_import may differ"
    )


def expert_extra(kind: str, target: str) -> tuple[str, str]:
    """Return ``(required_line, tail_note)`` for expert-attested scopes."""
    if kind == "external-dep":
        return EXTERNAL_DEP_CHECKS, ""
    if kind == "limit-weakening" and is_digest(target):
        return DIGEST_CHARTER_CHECKS, "; unreviewed digests stay with the owner"
    return "", ""


def digest_keys(
    target: str, roots: tuple[Path, Path], charts: tuple[Charters, Charters]
) -> list[str]:
    """Export a digest key only when the checkout changes existing module import fields."""
    return [] if digest_block_reason(roots, charts) else [target]
