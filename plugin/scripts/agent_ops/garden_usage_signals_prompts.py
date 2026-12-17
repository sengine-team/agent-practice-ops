"""Inventory configured instruction files and attribute structured load records."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from agent_ops.garden_usage_signals import Load, PromptFile, Window, identifier
from agent_ops.usage_event_fields import blocks, object_mapping, text_value

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

_LIMIT = 64


class PromptRoot(NamedTuple):
    scope: str
    path: Path
    names: tuple[str, ...]


def read_config(path: Path) -> tuple[Mapping[str, object], bool]:
    try:
        with path.open("rb") as stream:
            raw = stream.read(256 * 1024 + 1)
        if len(raw) <= 256 * 1024:
            return object_mapping(
                tomllib.loads(raw.decode()).get("garden_usage_signals")
            ), False
    except FileNotFoundError:
        return {}, False
    except (OSError, ValueError):
        return {}, True
    return {}, True


def inventory(config: Mapping[str, object]) -> tuple[tuple[PromptFile, ...], bool]:
    roots = [
        PromptRoot(
            "",
            Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"),
            ("CLAUDE.md",),
        ),
        PromptRoot(
            "",
            Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"),
            ("AGENTS.md",),
        ),
    ]
    configured = object_mapping(config.get("prompt_roots"))
    for scope, value in list(configured.items())[:_LIMIT]:
        if isinstance(value, str) and (path := Path(value)).is_absolute():
            roots.append(
                PromptRoot(
                    "" if scope == "global" else scope, path, ("CLAUDE.md", "AGENTS.md")
                )
            )
    files: dict[tuple[str, str], PromptFile] = {}
    for scope, base, names in roots:
        for name in names:
            file = _inventory_file(base, name, scope)
            files[scope, file.path] = file
    return tuple(files.values()), len(configured) > _LIMIT


def _inventory_file(base: Path, name: str, scope: str) -> PromptFile:
    path = base / name
    try:
        resolved = path.resolve()
        if not resolved.is_relative_to(base.resolve()):
            return PromptFile(str(path), scope, None, contained=False)
        return PromptFile(
            str(path.absolute()),
            scope,
            resolved.stat().st_size if resolved.is_file() else None,
        )
    except (OSError, RuntimeError):
        return PromptFile(str(path), scope, None, contained=False)


def loads(
    records: Sequence[Mapping[str, object]],
    window: Window,
    files: set[str],
) -> tuple[Load, ...]:
    """Decode native instruction attachments, retaining only trusted file sizes."""
    found: list[Load] = []
    for row in records:
        attachment = object_mapping(row.get("attachment"))
        if (row.get("type"), attachment.get("type")) != ("attachment", "instructions"):
            continue
        stamp, event = row.get("timestamp"), identifier(row.get("uuid"))
        if not event or not window.eligible(stamp):
            continue
        in_window = window.includes(Window.timestamp(stamp))
        for file in blocks(attachment.get("files")):
            path = text_value(file.get("path"))
            if path not in files:
                continue
            content = file.get("content")
            size = (
                len(content.encode("utf-8", errors="replace"))
                if in_window and isinstance(content, str)
                else None
            )
            found.append(Load(event, path, "instructions", size, in_window))
    return tuple(found)


def unique_loads(rows: Iterable[Load]) -> tuple[Load, ...]:
    found: dict[tuple[str, str], Load] = {}
    for row in rows:
        key = row.event_id, row.path
        prior = found.get(key, row)
        found[key] = (
            row
            if prior == row
            else Load(*key, row.component, None, prior.in_window and row.in_window)
        )
    return tuple(found.values())
