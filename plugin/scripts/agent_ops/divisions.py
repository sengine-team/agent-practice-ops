"""Division definitions, TOML parsing, and short Herdr workspace labels."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.divisions_io import (
    atomic_write as atomic_write,
)
from agent_ops.divisions_io import (
    file_lock as file_lock,
)
from agent_ops.divisions_io import (
    is_oversee_workspace as is_oversee_workspace,
)
from agent_ops.divisions_io import (
    make_id as make_id,
)
from agent_ops.divisions_io import read_divisions_config
from agent_ops.divisions_io import (
    read_json_list as read_json_list,
)
from agent_ops.divisions_io import (
    write_json_list as write_json_list,
)
from agent_ops.jsontypes import is_list
from agent_ops.sidecars import (
    require_orchestrator as require_orchestrator,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

_AGENT_NAME_MAX = 32
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_PDOMAIN_REMOTE = "https://github.com/pdomain/"
_OXIPNG_REPO = Path("/mnt/work/projects/oxipng-pybind")


def xdg_path(env_var: str, fallback: tuple[str, ...]) -> Path:
    """Resolve an XDG config or state directory for ``agent-ops``."""
    raw = os.environ.get(env_var)
    base = Path(raw) if raw else Path.home().joinpath(*fallback)
    return base / "agent-ops"


def config_path() -> Path:
    return xdg_path("XDG_CONFIG_HOME", (".config",)) / "config.toml"


def state_path() -> Path:
    return xdg_path("XDG_STATE_HOME", (".local", "state"))


@dataclass(frozen=True)
class Division:
    """One standing division (a group of repos or a standalone repo)."""

    name: str
    short: str = ""
    description: str = ""
    parent: str | None = None
    cwd: Path | None = None
    repos: tuple[Path, ...] = ()
    repo_prefixes: tuple[str, ...] = ()
    repo_globs: tuple[str, ...] = ()
    remote_prefixes: tuple[str, ...] = ()
    kind: str | None = None
    standalone: bool = False
    remotes: tuple[str, ...] = ()

    @property
    def tag(self) -> str:
        """Short acronym for Herdr labels, falling back to ``name``."""
        return self.short or self.name


def workspace_label(division: Division | str | None) -> str:
    """Return ``oversee`` for general staff, or ``<short>:ovr`` for a division."""
    if division is None:
        return "oversee"
    tag = division.tag if isinstance(division, Division) else division
    return f"{tag}:ovr"


GENERAL_WORKER_LABEL = "oversee:ao"
GENERAL_WORKER_TAB_PREFIX = "ao:"


def worker_workspace_label(division: Division | str | None) -> str:
    """Return ``<short>:ao`` for a division, or ``ao`` when none."""
    raw = division.tag if isinstance(division, Division) else (division or "")
    tag = raw.strip().lstrip("-")
    return f"{tag}:ao" if tag else "ao"


def is_worker_workspace(label: str) -> bool:
    """True for ``<short>:ao`` and legacy ``ao`` / ``agent-ops:*`` / ``agent-runs:*``."""
    return (
        label == "ao"
        or label.endswith(":ao")
        or label.startswith(("agent-ops:", "agent-runs:"))
    )


def agent_name(division: Division | str | None) -> str:
    """Return the Herdr agent name for general staff or a division leader."""
    if division is None:
        return "oversee"
    tag = division.tag if isinstance(division, Division) else division
    slug = _SLUG_RE.sub("-", tag.lower()).strip("-") or "div"
    return f"ovr-{slug}"[:_AGENT_NAME_MAX]


def _str_tuple(raw: object) -> tuple[str, ...]:
    if not is_list(raw):
        return ()
    return tuple(item.strip() for item in raw if isinstance(item, str) and item.strip())


def _path_tuple(raw: object) -> tuple[Path, ...]:
    return tuple(Path(item).expanduser() for item in _str_tuple(raw))


def _opt_str(raw: object) -> str:
    return raw.strip() if isinstance(raw, str) else ""


def _parse_one(name: str, entry: Mapping[str, object]) -> Division:
    cwd_raw = _opt_str(entry.get("cwd"))
    parent_raw = _opt_str(entry.get("parent"))
    kind_raw = _opt_str(entry.get("kind"))
    return Division(
        name=name,
        short=_opt_str(entry.get("short")),
        description=_opt_str(entry.get("description")),
        parent=parent_raw or None,
        cwd=Path(cwd_raw).expanduser() if cwd_raw else None,
        repos=_path_tuple(entry.get("repos")),
        repo_prefixes=_str_tuple(entry.get("repo_prefixes")),
        repo_globs=_str_tuple(entry.get("repo_globs")),
        remote_prefixes=_str_tuple(entry.get("remote_prefixes")),
        kind=kind_raw or None,
        remotes=_str_tuple(entry.get("remotes")),
    )


def _is_str_dict(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def parse_divisions(raw: object) -> dict[str, Division]:
    """Parse the ``[divisions]`` table from ``config.toml``."""
    if not _is_str_dict(raw):
        return {}
    found: dict[str, Division] = {}
    for key, value in raw.items():
        if key.strip() and _is_str_dict(value):
            found[key.strip()] = _parse_one(key.strip(), value)
    return found


def load_divisions(target: Path | None = None) -> dict[str, Division]:
    """Load configured divisions and apply the pdomain repository split."""
    source = config_path() if target is None else target
    found = parse_divisions(read_divisions_config(source))
    pdomain = found.get("pdomain")
    if pdomain is not None and _PDOMAIN_REMOTE in pdomain.remote_prefixes:
        found.setdefault(
            "oxipng-pybind",
            Division(
                name="oxipng-pybind",
                short="oxi",
                description="Python bindings for oxipng",
                cwd=_OXIPNG_REPO,
                repos=(_OXIPNG_REPO,),
                remotes=(f"{_PDOMAIN_REMOTE}oxipng-pybind",),
            ),
        )
    return found


def find_division(query: str, divisions: Mapping[str, Division]) -> Division | None:
    """Resolve a division by exact name or short acronym (case-insensitive)."""
    needle = query.strip()
    if not needle:
        return None
    if needle in divisions:
        return divisions[needle]
    lowered = needle.lower()
    for div in divisions.values():
        if div.name.lower() == lowered or (div.short and div.short.lower() == lowered):
            return div
    return None
