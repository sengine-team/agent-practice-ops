"""Configurable host/model pins for standing desks and owner chats."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Literal, cast

Kind = Literal["claude", "codex", "grok", "agy"]
KINDS: tuple[Kind, ...] = ("claude", "codex", "grok", "agy")
DEFAULT_KIND: Kind = "agy"
DEFAULT_AGY_MODEL = "gemini-4-neon-low"


def parse_kind(raw: object) -> Kind | None:
    """Return a valid host kind if ``raw`` matches ``KINDS``, else None."""
    return next((k for k in KINDS if raw == k), None)


def config_file(path: Path | None = None) -> Path:
    """Return ``$XDG_CONFIG_HOME/agent-ops/config.toml`` or ``path``."""
    if path is not None:
        return path
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "agent-ops" / "config.toml"


def read_pin(section: str, path: Path | None = None) -> tuple[Kind | None, str]:
    """Read configured ``kind`` and ``model`` from ``[desks]`` or ``[chat]``."""
    try:
        raw = tomllib.loads(config_file(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None, ""
    table = raw.get(section)
    if not isinstance(table, dict):
        return None, ""
    entries = cast("dict[str, object]", table)
    raw_kind, raw_model = entries.get("kind"), entries.get("model")
    kind = parse_kind(raw_kind.strip()) if isinstance(raw_kind, str) else None
    model = raw_model.strip() if isinstance(raw_model, str) else ""
    return kind, model


def effective_pin(section: str, path: Path | None = None) -> tuple[Kind, str]:
    """Return the effective ``(kind, model)`` for ``desks`` or ``chat``."""
    pin_kind, pin_model = read_pin(section, path)
    kind: Kind = pin_kind or DEFAULT_KIND
    model = pin_model or (DEFAULT_AGY_MODEL if kind == "agy" else "")
    return kind, model


def chat_host(
    explicit_kind: str = "", explicit_model: str | None = None
) -> tuple[Kind, str | None]:
    """Resolve ``agent-ops chat`` host and model from CLI flags or ``[chat]`` pin."""
    explicit = parse_kind(explicit_kind)
    if explicit is not None:
        default = DEFAULT_AGY_MODEL if explicit == "agy" else None
        return explicit, explicit_model or default
    pin_kind, pin_model = read_pin("chat")
    kind: Kind = pin_kind or DEFAULT_KIND
    default = DEFAULT_AGY_MODEL if kind == "agy" else None
    return kind, explicit_model or pin_model or default
