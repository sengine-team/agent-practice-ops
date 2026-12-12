"""Rewrite ``enabled`` for one ``[[offload]]`` host in host.toml."""

from __future__ import annotations

import re
import tomllib
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.jsontypes import is_list
from agent_ops.runs import atomic_write, file_lock

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_ENABLED = re.compile(r"^(\s*enabled\s*=\s*)(true|false)\b", re.IGNORECASE)
_NAME = re.compile(r"^\s*name\s*=")


def set_enabled(source: Path, name: str, enabled: bool) -> None:
    """Atomically set ``enabled`` for one named host in ``source``."""
    if not source.is_file():
        raise ValueError(f"offload config not found: {source}")
    with file_lock(source):
        text = source.read_text(encoding="utf-8")
        atomic_write(source, rewrite_enabled(text, name, enabled))


def rewrite_enabled(text: str, name: str, enabled: bool) -> str:
    """Return host.toml text with ``enabled`` set for ``name``."""
    lines = text.splitlines(keepends=True)
    start, end = find_block(lines, name)
    flag = "true" if enabled else "false"
    for index in range(start + 1, end):
        match = _ENABLED.match(lines[index].rstrip("\r\n"))
        if match is None:
            continue
        lines[index] = _ENABLED.sub(rf"\g<1>{flag}", lines[index], count=1)
        return "".join(lines)
    insert_at = start + 1
    for index in range(start + 1, end):
        if _NAME.match(lines[index].rstrip("\r\n")):
            insert_at = index + 1
            break
    newline = "\r\n" if lines[start].endswith("\r\n") else "\n"
    lines.insert(insert_at, f"enabled = {flag}{newline}")
    body = "".join(lines)
    return body if body.endswith("\n") else f"{body}\n"


def find_block(lines: Sequence[str], name: str) -> tuple[int, int]:
    """Return the line span of the ``[[offload]]`` block named ``name``."""
    starts = [index for index, line in enumerate(lines) if _offload_header(line)]
    for start in starts:
        end = len(lines)
        for index in range(start + 1, len(lines)):
            if _table_header(lines[index]):
                end = index
                break
        if _block_name(lines[start:end]) == name:
            return start, end
    raise ValueError(f"unknown offload host {name!r}")


def _header_text(line: str) -> str:
    return line.split("#", 1)[0].strip()


def _offload_header(line: str) -> bool:
    return _header_text(line) == "[[offload]]"


def _table_header(line: str) -> bool:
    text = _header_text(line)
    return text.startswith("[") and text.endswith("]")


def _block_name(lines: Sequence[str]) -> str:
    try:
        parsed: dict[str, object] = tomllib.loads("".join(lines))
    except tomllib.TOMLDecodeError:
        return ""
    raw = parsed.get("offload")
    if not is_list(raw) or not raw:
        return ""
    first = raw[0]
    if not _is_object_map(first):
        return ""
    name = first.get("name")
    return name.strip() if isinstance(name, str) else ""


def _is_object_map(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)
