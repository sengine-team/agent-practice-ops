"""Parse plan Markdown and validate source edits to its Units table."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import run_policy
from agent_ops.unit_rows import (
    COLUMNS,
    OPTIONAL_COLUMNS,
    bad_units_table,
    parse_unit_row,
    split_cells,
    validate_config_writes,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from agent_ops.run_policy import RunPolicy
    from agent_ops.unit_rows import Unit


def _section(lines: Sequence[str], heading: str) -> list[str]:
    """The lines under ``## <heading>``, up to the next heading of level 1 or 2."""
    found: list[str] = []
    inside = False
    for line in lines:
        text = line.strip()
        if text.startswith("#") and not text.startswith("###"):
            if inside:
                break
            inside = text.lstrip("#").strip().lower() == heading.lower()
            continue
        if inside:
            found.append(line)
    return found


def _check_graph(found: Sequence[Unit]) -> None:
    ids = [unit.id for unit in found]
    if len(set(ids)) != len(ids):
        raise bad_units_table("unit ids repeat")
    known = set(ids)
    for unit in found:
        for need in unit.depends_on:
            if need not in known or need == unit.id:
                raise bad_units_table(
                    f"unit {unit.id} depends on unknown unit {need!r}"
                )
    done: set[str] = set()
    pending = list(found)
    while pending:
        ready = [u for u in pending if set(u.depends_on) <= done]
        if not ready:
            raise bad_units_table("the units depend on each other in a cycle")
        done.update(u.id for u in ready)
        pending = [u for u in pending if u.id not in done]


def _header_extras(header: Sequence[str]) -> dict[str, int]:
    if tuple(header[: len(COLUMNS)]) != COLUMNS:
        raise bad_units_table(f"the columns must be {' | '.join(COLUMNS)}")
    extras: dict[str, int] = {}
    for idx, col in enumerate(header[len(COLUMNS) :], start=len(COLUMNS)):
        if col not in OPTIONAL_COLUMNS or col in extras:
            raise bad_units_table(f"unexpected optional column {col!r}")
        extras[col] = idx
    return extras


def _bullets(lines: Sequence[str], heading: str) -> list[str]:
    return [
        line.strip()[2:].strip().strip("`")
        for line in _section(lines, heading)
        if line.strip().startswith(("- ", "* "))
    ]


def parse_plan_full(
    text: str,
) -> tuple[list[Unit], list[str], list[str], RunPolicy | None]:
    """The units, integrator paths, config writes, and optional Run policy."""
    lines = text.splitlines()
    rows = [line for line in _section(lines, "Units") if line.strip().startswith("|")]
    if len(rows) < 2:
        raise bad_units_table("not found, or it has no header row and separator")
    extras = _header_extras([cell.lower() for cell in split_cells(rows[0])])
    if set(rows[1].replace("|", "").strip()) - set("-: "):
        raise bad_units_table("the second row must be the separator, such as |---|")
    found = [parse_unit_row(split_cells(row), extras) for row in rows[2:]]
    if not found:
        raise bad_units_table("it lists no units")
    _check_graph(found)
    integrator = _bullets(lines, "Integrator paths")
    try:
        integrator_config_writes = validate_config_writes(
            _bullets(lines, "Integrator config writes")
        )
    except ValueError as exc:
        raise ValueError(f"The plan's ## Integrator config writes: {exc}") from exc
    policy = run_policy.parse_run_policy(_section(lines, "Run policy"))
    return found, integrator, integrator_config_writes, policy


def parse_plan(text: str) -> tuple[list[Unit], list[str]]:
    """The units and integrator paths of a plan. Raises ValueError when malformed."""
    found, integrator, _, _ = parse_plan_full(text)
    return found, integrator


def only_inserted_unit_rows(before: str, source: str, allowed: Collection[str]) -> bool:
    """Require exact source preservation outside the newly delegated unit rows."""
    from difflib import SequenceMatcher

    rows = [
        line
        for line in _section(source.splitlines(keepends=True), "Units")
        if line.strip().startswith("|") and split_cells(line)[0] in allowed
    ]
    new_lines = source.splitlines(keepends=True)
    matcher = SequenceMatcher(
        None, before.splitlines(keepends=True), new_lines, autojunk=False
    )
    inserts: list[str] = []
    for tag, _, _, start, end in matcher.get_opcodes():
        if tag == "insert":
            inserts.extend(new_lines[start:end])
        elif tag != "equal":
            return False
    return inserts == rows and len(rows) == len(allowed)
