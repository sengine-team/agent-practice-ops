"""Settings, report, and runners for ``agent-ops host-clean``."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import cleanup_git
from agent_ops.commands import make_runner
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.commands import Runner

DEFAULT_RETENTION_HOURS = 336.0
_FETCH_ENV = {"GIT_TERMINAL_PROMPT": "0"}


@dataclass(frozen=True)
class HostCleanConfig:
    """The ``[host_clean]`` table of this host's ``host.toml``."""

    warm_root: Path | None = None
    workspace_roots: tuple[Path, ...] = ()
    retention_hours: float = DEFAULT_RETENTION_HOURS


@dataclass
class HostCleanReport:
    """What one host-scoped pass removed, kept, and could not do."""

    dry_run: bool
    removed: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    branches: list[str] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)
    panes: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class HostCleanRunners:
    """Git, Herdr, and fetch runners plus a reader of live process cwds.

    ``cwds`` returns None when the host has no ``/proc``; every tree then stays.
    """

    git: Runner
    herdr: Runner
    fetch: Runner | None
    cwds: Callable[[], tuple[Path, ...] | None]


def is_table(value: object) -> TypeGuard[dict[str, object]]:
    """Whether a parsed TOML value is a table."""
    return isinstance(value, dict)


def _as_path(raw: object) -> Path | None:
    return Path(raw).expanduser() if isinstance(raw, str) and raw.strip() else None


def load_config(path: Path) -> HostCleanConfig:
    """Parse ``[host_clean]``; a missing file or table configures nothing."""
    try:
        parsed: object = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return HostCleanConfig()
    table = parsed.get("host_clean") if is_table(parsed) else None
    if not is_table(table):
        return HostCleanConfig()
    raw_roots = table.get("workspace_roots")
    items = raw_roots if is_list(raw_roots) else []
    raw_hours = table.get("workspace_retention_hours")
    hours = (
        float(raw_hours)
        if isinstance(raw_hours, (int, float)) and not isinstance(raw_hours, bool)
        else -1.0
    )
    return HostCleanConfig(
        warm_root=_as_path(table.get("warm_root")),
        workspace_roots=tuple(p for i in items if (p := _as_path(i)) is not None),
        retention_hours=hours if hours >= 0 else DEFAULT_RETENTION_HOURS,
    )


def default_runners(*, fetch: bool) -> HostCleanRunners:
    """Real ``git`` and ``herdr`` runners and this host's ``/proc`` cwds."""
    fetcher = make_runner("git", seconds=60.0, env=_FETCH_ENV) if fetch else None
    return HostCleanRunners(
        make_runner("git"), make_runner("herdr"), fetcher, cleanup_git.proc_cwds
    )
