"""Owner-set work priority by repository or division, with aging for waiting work."""

from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.divisions import config_path, load_divisions

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

LEVELS = {"high": 0, "normal": 1, "low": 2}
NAMES = {rank: name for name, rank in LEVELS.items()}
NORMAL = LEVELS["normal"]
AGING_S = 30 * 60.0
DEFAULT_DIVISION_PRIORITIES: dict[str, int] = {
    "agent-practice": LEVELS["high"],
    "sys": LEVELS["high"],
}


def _division_priorities(parsed: dict[str, object]) -> dict[str, int]:
    raw_divs: object = parsed.get("divisions")
    if not _is_table(raw_divs):
        return {}
    out: dict[str, int] = {}
    for name, cfg in raw_divs.items():
        val = cfg.get("priority") if _is_table(cfg) else None
        if isinstance(val, str) and val in LEVELS:
            out[name] = LEVELS[val]
    return out


def _explicit_priorities(parsed: dict[str, object]) -> dict[str, int]:
    raw: object = parsed.get("priority")
    if not _is_table(raw):
        return {}
    return {
        key: LEVELS[value]
        for key, value in raw.items()
        if isinstance(value, str) and value in LEVELS
    }


def load_table(path: Path | None = None) -> dict[str, int]:
    """Read division and ``[priority]`` ranks from Agent Ops config; 0 is highest."""
    table = dict(DEFAULT_DIVISION_PRIORITIES)
    source = config_path() if path is None else path
    try:
        parsed = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return table
    table.update(_division_priorities(parsed))
    table.update(_explicit_priorities(parsed))
    return table


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def rank_for(
    repo_name: str,
    division: str,
    table: Mapping[str, int],
    parents: Mapping[str, str | None] | None = None,
) -> int:
    """The repository's own entry wins, then its division, then parent divisions."""
    if repo_name in table:
        return table[repo_name]
    chain = parents if parents is not None else _parents()
    seen: set[str] = set()
    name: str | None = division
    while name and name not in seen:
        if name in table:
            return table[name]
        seen.add(name)
        name = chain.get(name)
    return NORMAL


def effective(rank: int, waited_s: float) -> int:
    """Raise waiting work one level per ``AGING_S`` so low priority never starves."""
    return max(0, rank - int(max(0.0, waited_s) // AGING_S))


def _parents() -> dict[str, str | None]:
    return {name: div.parent for name, div in load_divisions().items()}
