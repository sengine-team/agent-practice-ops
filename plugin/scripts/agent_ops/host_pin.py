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
AGY_HIGH_MODEL = "gemini-4-neon-high"
DESK_POOL_KINDS: tuple[Kind, ...] = ("agy", "claude", "codex")
FAST_STRENGTHS = ("light", "fast")


def worker_effort(model: str) -> str:
    """Return the default effort for a recognized worker model family."""
    family = model.split("-")
    if any(name in family for name in ("sol", "neon", "opus", "astra", "fable")):
        return "low"
    if model.startswith("grok-") or any(
        name in family for name in ("sonnet", "terra", "hydrogen")
    ):
        return "medium"
    return ""


def agy_model_args(
    model: str | None, effort: str, *, hints: tuple[str, str]
) -> tuple[str, ...]:
    """Choose an agy worker tier and preserve explicitly requested native effort."""
    if not model:
        strength, requested_effort = hints
        effort = effort or requested_effort
        if effort not in ("high", "xhigh", "max") and strength in FAST_STRENGTHS:
            model = "gemini-4-hydrogen-medium"
        elif effort:
            model = (
                f"gemini-4-neon-{effort}"
                if effort in ("low", "medium")
                else AGY_HIGH_MODEL
            )
    args = ("--model", model or DEFAULT_AGY_MODEL)
    return (*args, "--effort", effort) if effort else args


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


def desk_pin(path: Path | None = None) -> tuple[Kind | None, str]:
    """Ignore obsolete Grok pins when resolving standing desks."""
    kind, model = read_pin("desks", path)
    return (kind, model) if desk_pin_allowed(kind, model) else (None, "")


def desk_pin_allowed(kind: str | None, model: str | None) -> bool:
    return kind != "grok" and not (model or "").startswith("grok-")


def pin_summary(section: str, path: Path) -> str:
    if section == "desks" and not any(desk_pin(path)):
        return "desks: quota-aware model rotation"
    raw_kind, raw_model = read_pin(section, path)
    kind, model = effective_pin(section, path)
    source = "configured" if (raw_kind or raw_model) else "default"
    return f"{section}: kind={kind} model={model or '-'} ({source})"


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
