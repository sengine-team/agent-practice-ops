"""Atomic, idempotent workspace folder-trust pre-approval for Claude Code and Codex."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.folder_trust_toml import update_codex_toml
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


def _config_path(
    env_key: str,
    rel: tuple[str, ...],
    environ: Mapping[str, str] | None,
) -> Path:
    env = os.environ
    if environ is not None and (env_key in environ or "HOME" in environ):
        env = environ
    if configured := env.get(env_key):
        return Path(configured).expanduser() / rel[-1]
    base = Path(env["HOME"]).expanduser() if env.get("HOME") else Path.home()
    return base.joinpath(*rel)


def claude_config_path(environ: Mapping[str, str] | None = None) -> Path:
    """Return ``$CLAUDE_CONFIG_DIR/.claude.json`` when set, else ``~/.claude.json``."""
    return _config_path("CLAUDE_CONFIG_DIR", (".claude.json",), environ)


def codex_config_path(environ: Mapping[str, str] | None = None) -> Path:
    """Return ``$CODEX_HOME/config.toml`` when set, else ``~/.codex/config.toml``."""
    return _config_path("CODEX_HOME", (".codex", "config.toml"), environ)


def _locked_update(
    path: Path,
    lock_name: str,
    cwd: Path | str,
    transform: Callable[[str, str], str | None],
) -> bool:
    try:
        if path.is_symlink() and not path.exists():
            return False
        target = path.resolve() if path.is_symlink() else path
        if target.is_dir():
            return False
        resolved = str(Path(cwd).expanduser().resolve())
        lock = divisions.state_path() / "locks" / lock_name
        with divisions.file_lock(lock):
            raw = target.read_text(encoding="utf-8") if target.exists() else ""
            updated = transform(raw, resolved)
            if updated is None:
                return False
            divisions.atomic_write(target, updated)
            return True
    except (OSError, UnicodeDecodeError):
        return False


def _update_claude_json(raw: str, resolved: str) -> str | None:
    data = loads_object(raw) if raw.strip() else JsonObject()
    if data is None:
        return None
    projects = data.setdefault("projects", JsonObject())
    if not isinstance(projects, JsonObject):
        return None
    entry = projects.setdefault(resolved, JsonObject())
    if not isinstance(entry, JsonObject) or entry.get("hasTrustDialogAccepted") is True:
        return None
    entry["hasTrustDialogAccepted"] = True
    return f"{json.dumps(data, indent=2, ensure_ascii=False)}\n"


def ensure_claude_folder_trust(
    cwd: Path | str,
    *,
    config_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Ensure Claude Code trusts ``cwd`` in ``~/.claude.json`` atomically."""
    path = claude_config_path(environ) if config_path is None else config_path
    return _locked_update(path, "folder-trust-claude", cwd, _update_claude_json)


def ensure_codex_folder_trust(
    cwd: Path | str,
    *,
    config_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Ensure Codex trusts ``cwd`` in ``~/.codex/config.toml`` atomically."""
    path = codex_config_path(environ) if config_path is None else config_path
    return _locked_update(path, "folder-trust-codex", cwd, update_codex_toml)


def preapprove_folder_trust(
    kind: str,
    cwd: Path | str,
    *,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Pre-approve workspace folder trust for Claude Code or Codex before launch."""
    fn = {
        "claude": ensure_claude_folder_trust,
        "codex": ensure_codex_folder_trust,
    }.get(kind)
    return fn(cwd, environ=environ) if fn is not None else False
