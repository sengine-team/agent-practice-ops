"""Read a repository's Sprawl charters, module files and baseline edges safely."""

from __future__ import annotations

import json
import re
import tomllib
from typing import TYPE_CHECKING

from agent_ops.jsontypes import is_list
from agent_ops.sprawl_delegations import is_table

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

_PATH = re.compile(r"[A-Za-z0-9_.+@-]+(?:/[A-Za-z0-9_.+@-]+)*")
_GLOB = re.compile(r"[A-Za-z0-9_.+@*?\[\]-]+(?:/[A-Za-z0-9_.+@*?\[\]-]+)*")

type Charters = Mapping[str, Mapping[str, object]]


def charters(root: Path) -> dict[str, dict[str, object]]:
    """Each [[module]] table in ``root``'s Sprawl config, by module name."""
    try:
        with (root / "agent-practice-sprawl.toml").open("rb") as source:
            entries: object = tomllib.load(source).get("module")
    except (OSError, ValueError):
        return {}
    found: dict[str, dict[str, object]] = {}
    for item in entries if is_list(entries) else ():
        name = item.get("name") if is_table(item) else None
        if is_table(item) and isinstance(name, str):
            found[name] = item
    return found


def _safe(path: str) -> bool:
    return _PATH.fullmatch(path) is not None and ".." not in path.split("/")


def module_files(root: Path, table: Mapping[str, object]) -> set[str]:
    """The safe relative file paths a [[module]] table's ``paths`` cover under ``root``."""
    paths = table.get("paths")
    found: set[str] = set()
    for pattern in paths if is_list(paths) else ():
        if not isinstance(pattern, str) or not _GLOB.fullmatch(pattern):
            continue
        if ".." in pattern.split("/"):
            continue
        try:
            hits = [p.relative_to(root).as_posix() for p in root.glob(pattern)]
        except (OSError, ValueError, NotImplementedError):
            hits = []
        found.update(h for h in [pattern, *hits] if _safe(h))
    return found


def baseline_edges(root: Path) -> set[str]:
    """The edge identities recorded in ``root``'s Sprawl baseline."""
    try:
        raw: object = json.loads(
            (root / ".agent-practice-sprawl/baseline.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return set()
    sections = raw.get("sections") if is_table(raw) else None
    edges = sections.get("edges") if is_table(sections) else None
    return set(edges) if is_table(edges) else set()
