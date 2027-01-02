"""Keep agent-practice-sprawl.toml arrays one sorted item per line.

A comment line inside an array starts a new sorted group.

Parallel workers each add one import or consumer to a module. When an
array sits on one line, two such edits always conflict at merge.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[2] / "agent-practice-sprawl.toml"
_ONE_LINE = re.compile(r"^([\w-]+) = \[(.+)\]$")
_ITEM = re.compile(r'^\s+("(?:[^"\\]|\\.)*"),$')


def test_multi_item_arrays_are_one_per_line() -> None:
    bad: list[str] = []
    for no, line in enumerate(CONFIG.read_text().splitlines(), 1):
        if m := _ONE_LINE.match(line):
            items = tomllib.loads(f"x = [{m[2]}]")["x"]
            if len(items) > 1:
                bad.append(f"{no}: {m[1]}")
    assert not bad, f"split these arrays one item per line: {bad}"


_UNSORTED_KEYS = frozenset({"command"})


def _array_groups(lines: list[str]) -> list[tuple[int, list[str]]]:
    groups: list[tuple[int, list[str]]] = []
    block: list[str] = []
    start = 0
    for no, line in enumerate(lines, 1):
        if line.endswith("= ["):
            key = line.partition(" = ")[0].strip()
            block, start = [], 0 if key in _UNSORTED_KEYS else no
            continue
        if not start:
            continue
        if m := _ITEM.match(line):
            block.append(tomllib.loads(f"x = {m[1]}")["x"])
        elif line.lstrip().startswith("#"):
            groups.append((start, block))
            block = []
        elif line == "]":
            groups.append((start, block))
            start = 0
    return groups


def test_multi_line_arrays_are_sorted() -> None:
    lines = CONFIG.read_text().splitlines()
    bad = [
        f"{start}: {lines[start - 1]}"
        for start, block in _array_groups(lines)
        if block != sorted(block)
    ]
    assert not bad, f"sort these arrays: {bad}"
