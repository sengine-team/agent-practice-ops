"""Where this host keeps its repos: an offload host's ``repo_root``, else local config."""

from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

PROJECTS_ROOT_ENV = "AGENT_OPS_PROJECTS_ROOT"
DEFAULT_PROJECTS_ROOT = Path("~/projects")


def projects_root(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    raw = env.get(PROJECTS_ROOT_ENV, "").strip()
    return (Path(raw) if raw else _configured_root()).expanduser()


def _configured_root() -> Path:
    """``[paths] projects_root`` in the user's ``config.toml``, else the default."""
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    source = base / "agent-ops/config.toml"
    try:
        return _read_root(source, source.stat().st_mtime_ns)
    except (OSError, ValueError):
        return DEFAULT_PROJECTS_ROOT


@lru_cache(maxsize=4)
def _read_root(source: Path, _changed: int) -> Path:
    table: object = tomllib.loads(source.read_text("utf-8")).get("paths")
    raw = cast("dict[str, object]", table) if isinstance(table, dict) else {}
    root = raw.get("projects_root")
    if isinstance(root, str) and root.strip():
        return Path(root.strip())
    return DEFAULT_PROJECTS_ROOT


def env_pairs(repo_root: str) -> tuple[tuple[str, str], ...]:
    """Carry a remote offload host's ``repo_root`` to its worker as the projects root."""
    return ((PROJECTS_ROOT_ENV, repo_root.rstrip("/") or "/"),) if repo_root else ()


def git_common_dir(repo: Path, *, require_checkout: bool = False) -> Path | None:
    marker = repo / ".git"
    if not marker.is_file():
        return marker
    text = marker.read_text(encoding="utf-8", errors="ignore").strip()
    prefix, _, target = text.partition(":")
    if prefix != "gitdir" or not target.strip():
        return None
    gitdir = (repo / target.strip()).resolve()
    commondir = gitdir / "commondir"
    if not commondir.is_file():
        return None if require_checkout else gitdir
    common = (gitdir / commondir.read_text(encoding="utf-8").strip()).resolve()
    if require_checkout and gitdir.parent != common / "worktrees":
        return None
    return common


def main_checkout(repo: Path) -> Path | None:
    """Return the verified main checkout for a standard Git worktree."""
    try:
        common = git_common_dir(repo.expanduser().resolve(), require_checkout=True)
        if common is None or common.name != ".git":
            return None
        if (common / "HEAD").is_file() and (common / "objects").is_dir():
            return common.parent
    except (OSError, RuntimeError, ValueError):
        return None
    return None
