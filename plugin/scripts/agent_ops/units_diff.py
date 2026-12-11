"""Plan comparison and drift detection for approved run units."""

from __future__ import annotations

from dataclasses import fields, replace
from typing import TYPE_CHECKING

from agent_ops.units_codec import Approval, Units, file_sha

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.unit_rows import Unit


def plan_changed(repo: Path, units: Units) -> bool:
    """Whether the plan file differs from the one ``units init`` read."""
    return file_sha(repo / units.plan) != units.plan_sha


def changed_fields(
    before: Units | Unit, after: Units | Unit, skip: str, prefix: str
) -> list[str]:
    """One line per field of two like records that differs, except ``skip``."""
    lines: list[str] = []
    for spec in fields(before):
        if spec.name == skip:
            continue
        old, new = getattr(before, spec.name), getattr(after, spec.name)
        if old != new:
            lines.append(f"{prefix}{spec.name} changed from {old!r} to {new!r}")
    return lines


def diff_units(approved: Units, current: Units) -> list[str]:
    """One line per change to a field other than a unit's ``status``."""
    lines = changed_fields(approved, current, "units", "")
    old = {unit.id: unit for unit in approved.units}
    new: dict[str, Unit] = {}
    for unit in current.units:
        if unit.id in new:
            lines.append(f"unit {unit.id} appears twice")
        new[unit.id] = unit
    lines.extend(
        f"unit {ident} was removed: {replace(unit, status='todo')!r}"
        for ident, unit in old.items()
        if ident not in new
    )
    lines.extend(
        f"unit {ident} was added: {replace(unit, status='todo')!r}"
        for ident, unit in new.items()
        if ident not in old
    )
    old_order = [ident for ident in old if ident in new]
    new_order = [ident for ident in new if ident in old]
    if old_order != new_order:
        lines.append(f"existing unit order changed from {old_order!r} to {new_order!r}")
    for ident, before_unit in old.items():
        after_unit = new.get(ident)
        if after_unit is None:
            continue
        lines.extend(
            changed_fields(before_unit, after_unit, "status", f"unit {ident}: ")
        )
    return lines


def drift(approval: Approval, current: Units, done: frozenset[str]) -> list[str]:
    """Changes since approval: any field but status, and a done unit with no
    passing ``units done`` record."""
    lines = diff_units(approval.units, current)
    lines.extend(
        f"unit {unit.id}: status is done, but no `agent-ops units done` passed"
        for unit in current.units
        if unit.status == "done" and unit.id not in done
    )
    return lines
