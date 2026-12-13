"""Where this host keeps its repos: an offload host's ``repo_root``, else main's default."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

PROJECTS_ROOT_ENV = "AGENT_OPS_PROJECTS_ROOT"
DEFAULT_PROJECTS_ROOT = Path("/mnt/work/projects")


def projects_root(environ: Mapping[str, str] | None = None) -> Path:
    """Return the root the dispatcher carried in ``AGENT_OPS_PROJECTS_ROOT``, or the default."""
    env = os.environ if environ is None else environ
    raw = env.get(PROJECTS_ROOT_ENV, "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_PROJECTS_ROOT


def env_pairs(repo_root: str) -> tuple[tuple[str, str], ...]:
    """Carry a remote offload host's ``repo_root`` to its worker as the projects root."""
    return ((PROJECTS_ROOT_ENV, repo_root.rstrip("/") or "/"),) if repo_root else ()
