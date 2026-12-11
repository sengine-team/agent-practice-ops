"""Identify verification inputs named by write tools and shell arguments."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

GUARD_FILE = "agent-ops-guard.toml"
_CONFIG_NAMES = (
    GUARD_FILE,
    "justfile",
    "Justfile",
    ".justfile",
    "Makefile",
    "GNUmakefile",
    "agent-verify.toml",
    "agent-practice-sprawl.toml",
    "sprawl.toml",
    "growth.toml",
    "pyproject.toml",
    "ruff.toml",
    ".ruff.toml",
    "pytest.ini",
    ".pytest.ini",
    "tox.ini",
    "setup.cfg",
    "pyrightconfig.json",
    "mypy.ini",
    ".mypy.ini",
    ".flake8",
    ".coveragerc",
    ".pre-commit-config.yaml",
    ".gitlint",
    ".yamllint",
    ".yamllint.yml",
    ".yamllint.yaml",
    ".shellcheckrc",
    ".clang-tidy",
    ".clang-format",
    "clippy.toml",
    ".clippy.toml",
    "Cargo.toml",
    "deny.toml",
    "package.json",
    "tsconfig*.json",
    "eslint.config.*",
    ".eslintrc*",
    ".eslintignore",
    ".prettierignore",
    ".prettierrc*",
    "prettier.config.*",
    "biome.json",
    "biome.jsonc",
    "vitest.config.*",
    "jest.config.*",
    "hooks.json",
)
_FLOOR = (
    *(f"**/{name}" for name in _CONFIG_NAMES),
    "**/.github/workflows/**",
    "**/.agent-practice-sprawl/**",
    "**/.sprawl/**",
    "**/.githooks/**",
    "**/.husky/**",
    "**/.claude/settings*.json",
    "**/.codex/config.toml",
    "**/.grok/settings.json",
    "**/.claude/hooks/**",
    "**/.codex/hooks/**",
    "**/.grok/hooks/**",
    "**/agent_verify/**",
    "**/.agents/skills/verify-app/**",
)


def patterns(repo: Path) -> tuple[str, ...]:
    """Load additive repo globs. An unreadable policy holds unapproved writes."""
    try:
        with (repo / GUARD_FILE).open("rb") as stream:
            config = tomllib.load(stream)
    except FileNotFoundError:
        return _FLOOR
    except (OSError, ValueError):
        return ("**",)
    raw: object = config.get("protected", [])
    if set(config) - {"protected"} or not is_list(raw):
        return ("**",)
    extra = [item for item in raw if isinstance(item, str) and item.strip()]
    if len(extra) != len(raw):
        return ("**",)
    return (*_FLOOR, *extra)


@dataclass(frozen=True)
class ConfigGuard:
    globs: tuple[str, ...]
    grants: frozenset[str]

    def denies(self, rel: str) -> bool:
        path = PurePosixPath(rel)
        return rel not in self.grants and any(
            path.full_match(glob) for glob in self.globs
        )


def config_guard_for(repo: Path, grants: Sequence[str]) -> ConfigGuard:
    return ConfigGuard(patterns(repo), frozenset(grants))
