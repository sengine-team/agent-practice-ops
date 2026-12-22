"""Resolve the Sprawl config selected for a repository and read its TOML."""

from __future__ import annotations

import tomllib
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.projects_root import main_checkout
from agent_ops.sidecars import resolve_sidecar, xdg_path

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


def charter_home(main: Path) -> tuple[Path, PurePosixPath] | None:
    """The repository that commits ``main``'s charter, and the charter's path in it.

    An upstream repository can keep its charter in the separate repository that
    ``[sidecars.<name>]`` names. A charter inside ``main`` wins.
    """
    if (inside := config_path(main)) is not None:
        return main, inside
    side, direct = resolve_sidecar(main), PurePosixPath(SPRAWL_TOML)
    if side is None or (main / direct).exists(follow_symlinks=False):
        return None
    home = side.dir.resolve()
    valid = main_checkout(home) == home and _config_file(home, direct)
    return (home, direct) if valid else None


def charter_repo(main: Path) -> Path:
    """The repository whose commits hold ``main``'s charter."""
    home = charter_home(main)
    return main if home is None else home[0]


def source_commit(state: Path, tree: Path, parent: str) -> str:
    """The commit to list source files at for a charter reviewed at ``parent``.

    A separate charter repository's commit does not exist in ``tree``, so its HEAD stands in.
    """
    return parent if state == tree else "HEAD"


def locate(tree: Path, main: Path) -> tuple[Path, PurePosixPath, Path] | None:
    """The checkout with ``tree``'s charter, the charter's path there and the source root."""
    if (config := checkout_config(tree, main=main)) is not None:
        return tree, PurePosixPath(config.relative_to(tree)), config.parent
    home = charter_home(main)
    return (*home, tree) if home is not None and home[0] != main else None
