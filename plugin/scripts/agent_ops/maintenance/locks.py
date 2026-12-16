"""Read Cargo.lock and uv.lock into registry coordinates and coverage gaps."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .core import LockedVersion, Package
from .jsonutil import is_object_dict, is_object_list

if TYPE_CHECKING:
    from collections.abc import Mapping

_CRATES = frozenset(
    {
        "registry+https://github.com/rust-lang/crates.io-index",
        "sparse+https://index.crates.io/",
    }
)
_PYPI = "https://pypi.org/simple"
_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?")


@dataclass(frozen=True)
class ParsedLocks:
    locked: tuple[LockedVersion, ...]
    gaps: tuple[str, ...]


def parse_locks(files: Mapping[str, str]) -> ParsedLocks:
    """Parse configured lock texts. Unknown filenames become coverage gaps."""
    locked: list[LockedVersion] = []
    gaps: list[str] = []
    for path in sorted(files):
        name = path.rsplit("/", 1)[-1]
        if name == "Cargo.lock":
            _cargo(files[path], locked, gaps)
        elif name == "uv.lock":
            _uv(files[path], locked, gaps)
        else:
            gaps.append(f"unsupported-lock:{path}")
    unique = tuple(sorted(set(locked)))
    return ParsedLocks(unique, tuple(sorted(set(gaps))))


def _table(value: object) -> dict[str, object] | None:
    if not is_object_dict(value):
        return None
    return dict(value)


def _packages(text: str) -> list[dict[str, object]] | None:
    try:
        raw: object = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    table = _table(raw)
    rows = None if table is None else table.get("package")
    if not is_object_list(rows):
        return None
    found: list[dict[str, object]] = []
    for row in rows:
        parsed = _table(row)
        if parsed is not None:
            found.append(parsed)
    return found


def _identity(row: dict[str, object]) -> tuple[str, str] | None:
    name, version = row.get("name"), row.get("version")
    if not isinstance(name, str) or not isinstance(version, str) or not name:
        return None
    return name, version


def _cargo(text: str, locked: list[LockedVersion], gaps: list[str]) -> None:
    rows = _packages(text)
    if rows is None:
        gaps.append("cargo:unreadable")
        return
    for row in rows:
        identity = _identity(row)
        source = row.get("source")
        if identity is None:
            gaps.append("cargo:malformed")
            continue
        if source is None:
            continue
        if not isinstance(source, str):
            gaps.append("cargo:malformed")
            continue
        if source in _CRATES and _NAME.fullmatch(identity[0]):
            locked.append(
                LockedVersion(Package("crates.io", identity[0].lower()), identity[1])
            )
        else:
            gaps.append(f"cargo:{source}")


def _pypi_name(name: str) -> str | None:
    if _NAME.fullmatch(name) is None:
        return None
    return re.sub(r"[-_.]+", "-", name).lower()


def _uv(text: str, locked: list[LockedVersion], gaps: list[str]) -> None:
    rows = _packages(text)
    if rows is None:
        gaps.append("uv:unreadable")
        return
    for row in rows:
        identity = _identity(row)
        if identity is None:
            gaps.append("uv:malformed")
            continue
        _uv_row(identity, row.get("source"), locked, gaps)


def _uv_row(
    identity: tuple[str, str],
    source: object,
    locked: list[LockedVersion],
    gaps: list[str],
) -> None:
    table = _table(source)
    if table is None:
        gaps.append("uv:malformed")
        return
    if "virtual" in table:
        return
    registry = table.get("registry")
    if isinstance(registry, str):
        normalized = _pypi_name(identity[0])
        if registry == _PYPI and normalized is not None:
            locked.append(LockedVersion(Package("PyPI", normalized), identity[1]))
        else:
            gaps.append(f"uv:registry:{registry}")
        return
    for kind in ("git", "path", "editable", "url", "directory"):
        value = table.get(kind)
        if isinstance(value, str):
            gaps.append(f"uv:{kind}:{value}")
            return
    gaps.append("uv:unsupported")
