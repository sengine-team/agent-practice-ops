"""Host paths for maintenance config and state."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

_ID = re.compile(r"[a-z0-9][a-z0-9_-]*")


@dataclass(frozen=True)
class Roots:
    """Directories that hold one file per configured repository."""

    config_dir: Path
    state_dir: Path


def default_roots() -> Roots:
    """Resolve the XDG config and state directories for this host."""
    config_home = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    state_home = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return Roots(
        Path(config_home) / "agent-ops" / "maintenance.d",
        Path(state_home) / "agent-ops" / "maintenance",
    )


def config_path(roots: Roots, repo_id: str) -> Path:
    """Return the TOML path for ``repo_id``."""
    return roots.config_dir / f"{_repo_id(repo_id)}.toml"


def state_path(roots: Roots, repo_id: str) -> Path:
    """Return the JSON state path for ``repo_id``."""
    return roots.state_dir / f"{_repo_id(repo_id)}.json"


def _repo_id(repo_id: str) -> str:
    if _ID.fullmatch(repo_id) is None:
        raise ValueError("invalid maintenance repo ID")
    return repo_id
