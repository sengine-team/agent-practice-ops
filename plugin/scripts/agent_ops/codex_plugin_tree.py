"""What a plugin ships: its Codex hooks, and a fingerprint of its tree to compare installs with."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

SYMLINK = "symlink"
_SKIPPED_DIRS = frozenset({"__pycache__"})


_AGENT_OPS = re.compile(r"agent-ops@agent-practice-ops-local(?:-[a-f0-9]{64})?")


def managed_agent_ops(plugin_id: str) -> bool:
    """Recognize the legacy and content-addressed Agent Ops selectors."""
    return _AGENT_OPS.fullmatch(plugin_id) is not None


def _file_digest(path: Path) -> str:
    if path.is_symlink():
        return SYMLINK
    mode = "x" if path.stat().st_mode & stat.S_IXUSR else "-"
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return f"{digest}:{mode}"


def tree_digest(root: Path) -> dict[str, str]:
    """Map each file under ``root`` to its SHA-256 and exec bit, skipping bytecode caches.

    A symlink maps to ``SYMLINK`` instead, so a tree holding one never matches.
    """
    digest: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if _SKIPPED_DIRS.intersection(rel.parts) or path.suffix == ".pyc":
            continue
        if path.is_symlink() or path.is_file():
            digest[rel.as_posix()] = _file_digest(path)
    return digest


@dataclass(frozen=True)
class ShippedPlugin:
    """A plugin's id, the source tree it was installed from, and its hooks file."""

    plugin_id: str
    root: Path
    hooks_file: str


def json_objects(value: object) -> list[JsonObject]:
    """The JSON objects in ``value`` when it is an array; empty otherwise."""
    return [v for v in value if isinstance(v, JsonObject)] if is_list(value) else []


def _snake(event: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()


def hooks_in_file(path: Path, prefix: str) -> dict[str, str]:
    """Map each hook in ``path`` to its Codex key (prefixed by ``prefix``) and command."""
    data = loads_object(path.read_text(encoding="utf-8"))
    events = data.get("hooks") if data is not None else None
    found: dict[str, str] = {}
    for event, groups in events.items() if isinstance(events, JsonObject) else ():
        for g_idx, group in enumerate(json_objects(groups)):
            for h_idx, handler in enumerate(json_objects(group.get("hooks"))):
                found[f"{prefix}:{_snake(event)}:{g_idx}:{h_idx}"] = str(
                    handler.get("command")
                )
    return found


def user_hooks_path(home: Path) -> Path | None:
    """Return ``home / 'hooks.json'`` when present and owner-only writable, else None."""
    path = home / "hooks.json"
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path} is not a regular file")
    for item in (home, path):
        info = item.stat()
        if info.st_uid != os.getuid():
            raise ValueError(f"{item} belongs to another user")
        if info.st_mode & 0o022:
            raise ValueError(f"{item} is writable by others")
    return path


def user_hook_problem(
    hook: JsonObject, expected: Mapping[str, str], resolved: Path
) -> str | None:
    """Why a listed user hook cannot be trusted, or None when it matches ``resolved``."""
    key = str(hook.get("key", ""))
    if key not in expected or hook.get("command") != expected[key]:
        return f"{key}: command differs from {resolved}"
    current = hook.get("currentHash")
    if not isinstance(current, str) or not current:
        return f"{key}: Codex reported no usable hash"
    return None


def filter_user_hooks(
    hooks: list[JsonObject], hooks_path: Path
) -> tuple[dict[str, str], list[JsonObject]]:
    """Return expected commands and enabled listed hooks for ``hooks_path``."""
    resolved = hooks_path.resolve()
    expected = {
        **hooks_in_file(hooks_path, str(resolved)),
        **hooks_in_file(hooks_path, str(hooks_path)),
    }
    ours = [
        h
        for h in hooks
        if h.get("source") == "user"
        and h.get("enabled") is not False
        and h.get("sourcePath") == str(hooks_path)
    ]
    return expected, ours


def shipped_hooks(plugin: ShippedPlugin) -> dict[str, str]:
    """Map each hook ``plugin`` ships to its Codex key and command template."""
    return hooks_in_file(
        plugin.root / plugin.hooks_file, f"{plugin.plugin_id}:{plugin.hooks_file}"
    )
