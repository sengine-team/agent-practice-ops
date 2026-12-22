"""Distinguish ordinary documentation from instructions and protected configuration."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

AGENT_INSTRUCTION = "agent-instruction"
CONFIG = "config"
NOT_DOCS = "not-docs"
_INSTRUCTION_NAMES = frozenset(
    {
        "AGENTS.md",
        "CLAUDE.md",
        "CLAUDE.local.md",
        "GEMINI.md",
        "AGENT-PRACTICE-DOCS.md",
        "SKILL.md",
    }
)
_HARNESS_DIRS = frozenset(
    {"skills", "hooks", "agents", "commands", ".claude", ".codex", ".agents", ".grok"}
)
_CONFIG_SUFFIXES = frozenset({".toml", ".json", ".yaml", ".yml", ".ini", ".cfg"})
_DOC_TEXT = {".txt", ".rst", ".adoc", ".mdx", ".puml", ".iuml", ".mmd", ".dot"}
_DOC_IMAGES = {".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf"}
_DOC_ASSETS = frozenset(_DOC_TEXT | _DOC_IMAGES)


def docs_only_reason(rel: str, denies: Callable[[str], bool]) -> str:
    path = PurePosixPath(rel)
    if path.name in _INSTRUCTION_NAMES or _HARNESS_DIRS & set(path.parts[:-1]):
        return AGENT_INSTRUCTION
    if denies(rel) or path.suffix in _CONFIG_SUFFIXES or path.name == "justfile":
        return CONFIG
    if path.suffix == ".md" or (
        rel.startswith("docs/") and path.suffix.lower() in _DOC_ASSETS
    ):
        return ""
    return NOT_DOCS
