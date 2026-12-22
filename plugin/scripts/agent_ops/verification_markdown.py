"""Locate the acceptance TOML and units table in a Markdown plan."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from agent_ops.unit_rows import split_cells

if TYPE_CHECKING:
    from collections.abc import Iterator

_CONTRACT = "Acceptance contract"
_UNITS = {"Units", "Implementation units", "Work units and budgets"}
_HEADING = re.compile(r" {0,3}(#{1,2})[ \t]+(.+?)\s*#*\s*")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


def _read_fence(lines: Iterator[str], fence: str, *, contract: bool) -> str:
    body: list[str] = []
    for line in lines:
        if (
            (marker := _FENCE.fullmatch(line))
            and marker[1].startswith(fence)
            and not marker[2].strip()
        ):
            return "\n".join(body)
        if contract:
            body.append(line)
    if contract:
        raise ValueError("expected a closed TOML block under ## Acceptance contract")
    return ""


def contract_section(text: str) -> tuple[str | None, list[str]]:
    """Return the acceptance TOML and table rows outside Markdown fences."""
    return contract_lines(iter(text.splitlines()))


def contract_lines(lines: Iterator[str]) -> tuple[str | None, list[str]]:
    """Read normalized Markdown lines without retaining unrelated plan sections."""
    section = ""
    blocks: list[str] = []
    rows: list[str] = []
    for line in lines:
        if marker := _FENCE.fullmatch(line):
            contract = section == _CONTRACT and marker[2].strip() == "toml"
            body = _read_fence(lines, marker[1], contract=contract)
            if contract:
                blocks.append(body)
        elif heading := _HEADING.fullmatch(line):
            section = heading[2] if heading[1] == "##" else ""
        elif section in _UNITS and line.lstrip().startswith("|"):
            rows.append(line)
    if len(blocks) > 1:
        raise ValueError("expected one TOML block under ## Acceptance contract")
    return (blocks[0] if blocks else None), rows


def unit_dependencies(rows: list[str]) -> dict[str, frozenset[str]]:
    """Read explicit prerequisite IDs, including legacy numbered unit tables."""
    if len(rows) < 3:
        raise ValueError("expected a units table with at least one unit")
    header = [cell.strip("`").lower() for cell in split_cells(rows[0])]
    if any(not re.fullmatch(r":?-+:?", cell) for cell in split_cells(rows[1])):
        raise ValueError("expected a units table header separator")
    column = header.index("id") if "id" in header else 0
    dependency = header.index("depends_on") if "depends_on" in header else None
    units: dict[str, frozenset[str]] = {}
    for line in rows[2:]:
        cells = split_cells(line)
        if len(cells) != len(header):
            raise ValueError(f"malformed units table row: {line}")
        label = cells[column].strip("`")
        if "id" not in header:
            match = re.match(r"[0-9]+\b", label)
            label = match[0] if match else ""
        if not label or label in units:
            raise ValueError(f"missing or duplicate unit ID in units table: {line}")
        units[label] = _dependency_ids(cells, dependency)
    return units


def _dependency_ids(cells: list[str], column: int | None) -> frozenset[str]:
    if column is None:
        return frozenset()
    return frozenset(part.strip().strip("`") for part in cells[column].split(",")) - {
        "",
        "-",
    }


def unit_ids(rows: list[str]) -> set[str]:
    return set(unit_dependencies(rows))
