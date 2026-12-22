"""Resolve the Sprawl config selected for a repository and read its TOML."""

from __future__ import annotations

import tomllib
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.projects_root import main_checkout
from agent_ops.sidecars import xdg_path

if TYPE_CHECKING:
    from pathlib import Path

SPRAWL_TOML = "agent-practice-sprawl.toml"
BASELINE_PATH = ".agent-practice-sprawl/baseline.json"


def is_table(value: object) -> TypeGuard[dict[str, object]]:
    """Whether a decoded TOML value is a table."""
    return isinstance(value, dict)


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def read_toml(path: Path) -> dict[str, object] | None:
    """Read a TOML file into a table, or None on read or parse error."""
    try:
        with path.open("rb") as source:
            loaded: object = tomllib.load(source)
    except (OSError, ValueError):
        return None
    return loaded if is_table(loaded) else None


def _config_file(repo: Path, relative: PurePosixPath) -> bool:
    path = repo / relative
    try:
        return (
            path.is_file(follow_symlinks=False)
            and path.resolve().is_relative_to(repo.resolve())
            and read_toml(path) is not None
        )
    except (OSError, RuntimeError, ValueError):
        return False


def _sidecar(repo: Path) -> PurePosixPath | None:
    settings = xdg_path("XDG_CONFIG_HOME", (".config",)) / "config.toml"
    rows: object = (read_toml(settings) or {}).get("sprawl_roots")
    if not _is_list(rows):
        return None
    roots = [
        row.get("root")
        for row in rows
        if is_table(row) and row.get("repo") == str(repo)
    ]
    if len(roots) != 1 or not isinstance(root := roots[0], str) or not root:
        return None
    relative = PurePosixPath(root)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    sidecar = relative / SPRAWL_TOML
    return sidecar if _config_file(repo, sidecar) else None


def config_path(repo: Path) -> PurePosixPath | None:
    """Select the repo-relative config from the main checkout and owner settings."""
    direct = PurePosixPath(SPRAWL_TOML)
    try:
        repo = main_checkout(repo) or repo.resolve()
        (repo / direct).lstat()
    except FileNotFoundError:
        pass
    except (OSError, RuntimeError, ValueError):
        return None
    else:
        return direct if _config_file(repo, direct) else None
    return _sidecar(repo)


def checkout_config(tree: Path, *, main: Path | None = None) -> Path | None:
    """Map the main checkout's selection into a tree without probing alternatives."""
    relative = config_path(tree if main is None else main)
    if relative is None or not _config_file(tree, relative):
        return None
    return tree / relative
