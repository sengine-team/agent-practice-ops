"""Read and validate a plan's acceptance contract without running its checks."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from typing import TypeIs

from agent_ops.verification_checks import Check, is_array, parse_check, required_text
from agent_ops.verification_markdown import contract_section, unit_ids


@dataclass(frozen=True)
class UnitContract:
    id: str
    title: str
    checks: tuple[Check, ...]


def _is_table(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)  # TOML table keys are strings.


def _tables(value: object, field: str) -> list[dict[str, object]]:
    if not is_array(value) or not value:
        raise ValueError(f"{field} must contain at least one table")
    tables: list[dict[str, object]] = []
    for item in value:
        if not _is_table(item):
            raise ValueError(f"{field} must contain only tables")
        tables.append(dict(item))
    return tables


def parse_contract(text: str) -> tuple[UnitContract, ...] | None:
    """Return verified contract data, or None when the plan has no contract."""
    block, rows = contract_section(text)
    if block is None:
        return None
    document: dict[str, object] = tomllib.loads(block)
    if document.keys() != {"unit"}:
        raise ValueError("acceptance contract must contain only unit tables")
    units: dict[str, UnitContract] = {}
    for data in _tables(document["unit"], "unit"):
        unit_id = required_text(data.pop("id", None), "unit ID")
        if unit_id in units:
            raise ValueError(f"duplicate contract unit ID: {unit_id}")
        try:
            title = required_text(data.pop("title"), "title") if "title" in data else ""
            checks = tuple(
                parse_check(item) for item in _tables(data.pop("check", None), "checks")
            )
            if data:
                raise ValueError(f"unexpected fields: {', '.join(sorted(data))}")
        except ValueError as exc:
            raise ValueError(f"unit {unit_id}: {exc}") from exc
        units[unit_id] = UnitContract(unit_id, title, checks)
    expected = unit_ids(rows)
    missing = ", ".join(sorted(expected - units.keys()))
    extra = ", ".join(sorted(units.keys() - expected))
    if missing or extra:
        raise ValueError(
            f"contract IDs differ from units table (missing: {missing or 'none'}; extra: {extra or 'none'})"
        )
    return tuple(units.values())
