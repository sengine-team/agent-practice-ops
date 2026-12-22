"""Parse individual Units table rows and their fields."""

from __future__ import annotations

import glob
import re
import shlex
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from agent_ops.tiers import (
    DEFAULT_IRREVERSIBILITY,
    DEFAULT_MODE,
    DEFAULT_TIER,
    Mode,
    Tier,
    parse_irreversibility,
    parse_mode,
    parse_tier,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

UnitStatus = Literal["todo", "claimed", "done", "blocked"]
COLUMNS = ("id", "title", "modules", "depends_on", "skeleton", "check")
OPTIONAL_COLUMNS = frozenset(
    {"tier", "mode", "irreversibility", "config_writes", "machine"}
)
UNIT_ID_RULE = "[a-z0-9][a-z0-9-]*"
UNIT_ID = re.compile(UNIT_ID_RULE)
# ``run/<id>/integration`` is the run's integration branch, so no unit has it.
RESERVED_IDS = frozenset({"integration"})
_YES = frozenset({"yes", "true"})
_NO = frozenset({"no", "false"})
_NONE = frozenset({"", "-"})
_CODE = re.compile(r"`([^`]+)`")


@dataclass
class Unit:
    """One row of the plan's ``## Units`` table, with its current status."""

    id: str
    title: str
    modules: list[str]
    depends_on: list[str]
    skeleton: bool
    check: list[str]
    status: UnitStatus = "todo"
    tier: Tier = DEFAULT_TIER
    mode: Mode = DEFAULT_MODE
    irreversibility: int = DEFAULT_IRREVERSIBILITY
    config_writes: list[str] = field(default_factory=list)
    machine: Literal["main", "remote"] = "main"


def placement(value: object) -> Literal["main", "remote"]:
    if value == "remote":
        return "remote"
    if value == "main":
        return "main"
    raise ValueError("machine must be main or remote")


def is_repo_file(path: str) -> bool:
    """Recognize an exact, canonical repo-relative Git path."""
    return (
        "\x00" not in path
        and "\\" not in path
        and all(part.lower() not in {"", ".", "..", ".git"} for part in path.split("/"))
    )


def validate_config_writes(paths: Sequence[str]) -> list[str]:
    """Validate exact repo paths authorized to change protected configuration."""
    if any(not is_repo_file(path) or glob.has_magic(path) for path in paths):
        raise ValueError("config_writes must contain exact repo-relative paths")
    if len(set(paths)) != len(paths):
        raise ValueError("config_writes repeats a path")
    return list(paths)


def config_writes(cell: str | None) -> list[str]:
    """Parse exact repo paths authorized to change protected configuration."""
    return validate_config_writes([] if cell is None else _names(cell))


def bad_units_table(problem: str) -> ValueError:
    return ValueError(f"The plan's ## Units table: {problem}")


def split_cells(line: str) -> list[str]:
    """Split a table row on ``|`` outside backticks."""
    body = line.strip()
    body = body.removeprefix("|")
    body = body.removesuffix("|")
    cells: list[str] = []
    current: list[str] = []
    in_code = False
    for ch in body:
        if ch == "`":
            in_code = not in_code
        if ch == "|" and not in_code:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    cells.append("".join(current).strip())
    return cells


def _names(cell: str) -> list[str]:
    if cell.strip() in _NONE:
        return []
    return [part.strip().strip("`") for part in cell.split(",") if part.strip()]


def _optional_cell(
    cells: Sequence[str], extras: Mapping[str, int], name: str
) -> str | None:
    idx = extras.get(name)
    if idx is None:
        return None
    val = cells[idx].strip()
    return None if val in _NONE else val


def _parse_extras(
    ident: str, cells: Sequence[str], extras: Mapping[str, int]
) -> tuple[Tier, Mode, int, list[str]]:
    tier_raw = _optional_cell(cells, extras, "tier")
    mode_raw = _optional_cell(cells, extras, "mode")
    rev_raw = _optional_cell(cells, extras, "irreversibility")
    config_raw = _optional_cell(cells, extras, "config_writes")
    try:
        tier = DEFAULT_TIER if tier_raw is None else parse_tier(tier_raw)
        mode = DEFAULT_MODE if mode_raw is None else parse_mode(mode_raw)
        rev = (
            DEFAULT_IRREVERSIBILITY
            if rev_raw is None
            else parse_irreversibility(rev_raw)
        )
    except ValueError as exc:
        raise bad_units_table(f"unit {ident}: {exc}") from exc
    try:
        writes = config_writes(config_raw)
    except ValueError as exc:
        raise bad_units_table(f"unit {ident}: {exc}") from exc
    return tier, mode, rev, writes


def parse_unit_row(
    cells: Sequence[str], extras: Mapping[str, int] | None = None
) -> Unit:
    col_map = extras or {}
    expected = len(COLUMNS) + len(col_map)
    if len(cells) != expected:
        raise bad_units_table(f"a row has {len(cells)} cells, not {expected}")
    ident, title, mods, depends, skeleton, check = cells[: len(COLUMNS)]
    if UNIT_ID.fullmatch(ident) is None:
        raise bad_units_table(f"unit id {ident!r} must match {UNIT_ID_RULE}")
    if ident in RESERVED_IDS:
        raise bad_units_table(
            f"unit id {ident!r} is reserved for the run's integration branch"
        )
    flag = skeleton.strip().lower()
    if flag not in _YES | _NO:
        raise bad_units_table(
            f"unit {ident}: skeleton must be yes or no, not {skeleton!r}"
        )
    code = _CODE.fullmatch(check.strip())
    if code is None:
        raise bad_units_table(f"unit {ident}: check must be one command in backticks")
    try:
        command = shlex.split(code.group(1))
    except ValueError as exc:
        raise bad_units_table(f"unit {ident}: cannot split its check: {exc}") from exc
    if not command:
        raise bad_units_table(f"unit {ident}: check is empty")
    tier, mode, rev, writes = _parse_extras(ident, cells, col_map)
    return Unit(
        id=ident,
        title=title,
        modules=_names(mods),
        depends_on=_names(depends),
        skeleton=flag in _YES,
        check=command,
        tier=tier,
        mode=mode,
        irreversibility=rev,
        config_writes=writes,
        machine=placement(_optional_cell(cells, col_map, "machine") or "main"),
    )
