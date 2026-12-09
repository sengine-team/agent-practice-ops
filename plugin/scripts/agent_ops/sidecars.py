"""Sidecar directories for upstream/third-party repos we do not own."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Mapping


def _xdg(env_var: str, fallback: tuple[str, ...]) -> Path:
    raw = os.environ.get(env_var)
    return (Path(raw) if raw else Path.home().joinpath(*fallback)) / "agent-ops"


@dataclass(frozen=True)
class Sidecar:
    """Maps an upstream ``repo`` to an out-of-repo ``dir`` for plans and notes."""

    name: str
    repo: Path
    dir: Path


def _is_str_dict(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _opt_str(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def parse_sidecars(raw: object) -> dict[str, Sidecar]:
    """Parse ``[sidecars.<name>]`` entries from ``config.toml``."""
    if not _is_str_dict(raw):
        return {}
    found: dict[str, Sidecar] = {}
    for key, value in raw.items():
        name = key.strip()
        if not name or not _is_str_dict(value):
            continue
        repo_raw = _opt_str(value.get("repo"))
        if not repo_raw:
            continue
        dir_raw = _opt_str(value.get("dir"))
        sidecar_dir = (
            Path(dir_raw).expanduser()
            if dir_raw
            else _xdg("XDG_STATE_HOME", (".local", "state")) / "sidecars" / name
        )
        found[name] = Sidecar(name, Path(repo_raw).expanduser(), sidecar_dir)
    return found


def load_sidecars(target: Path | None = None) -> dict[str, Sidecar]:
    """Load configured sidecars from ``config.toml``."""
    source = (
        _xdg("XDG_CONFIG_HOME", (".config",)) / "config.toml"
        if target is None
        else target
    )
    if not source.is_file():
        return {}
    try:
        parsed = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return parse_sidecars(parsed.get("sidecars"))


def resolve_sidecar(
    repo: Path, sidecars: Mapping[str, Sidecar] | None = None
) -> Sidecar | None:
    """Return the configured ``Sidecar`` for ``repo``, or ``None``."""
    loaded = load_sidecars() if sidecars is None else sidecars
    resolved = repo.resolve()
    for item in loaded.values():
        if item.repo.resolve() == resolved:
            return item
    return None
