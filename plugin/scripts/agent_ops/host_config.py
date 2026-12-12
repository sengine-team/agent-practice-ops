"""Optional local host settings for portable Agent Ops cleanup.

The file is ``${XDG_CONFIG_HOME:-$HOME/.config}/agent-practice/host.toml``.
Missing or broken files keep portable defaults. No machine-specific path is
baked into those defaults.
"""

from __future__ import annotations

import os
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Mapping

DEFAULT_STATE_RETENTION_DAYS = 21.0
DEFAULT_HOST_SESSION_RETENTION_DAYS = 30.0


@dataclass(frozen=True)
class HostConfig:
    """Resolved cleanup settings for one host."""

    state_retention_days: float = DEFAULT_STATE_RETENTION_DAYS
    host_session_retention_days: float = DEFAULT_HOST_SESSION_RETENTION_DAYS
    host_sessions: bool = False
    fast_tmp: Path = Path()
    projects: tuple[Path, ...] = ()


def _home() -> Path:
    return Path(os.environ.get("HOME") or Path.home())


def host_config_path() -> Path:
    """Return the optional host.toml path under the XDG config home."""
    raw = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(raw) if raw else _home() / ".config"
    return base / "agent-practice" / "host.toml"


def default_fast_tmp(environ: Mapping[str, str] | None = None) -> Path:
    """Return a portable fast-tmp root from TMPDIR, XDG_RUNTIME_DIR, or the OS temp dir."""
    env = os.environ if environ is None else environ
    tmp = env.get("TMPDIR", "").strip()
    if tmp:
        return Path(tmp)
    runtime = env.get("XDG_RUNTIME_DIR", "").strip()
    if runtime:
        return Path(runtime)
    return Path(tempfile.gettempdir())


def _days(raw: object, fallback: float) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return fallback
    value = float(raw)
    return value if value >= 0 else fallback


def _flag(raw: object, fallback: bool) -> bool:
    return raw if isinstance(raw, bool) else fallback


def _path(raw: object) -> Path | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    return Path(raw).expanduser()


def _projects(raw: object) -> tuple[Path, ...]:
    if not is_list(raw):
        return ()
    found: list[Path] = []
    for item in raw:
        path = _path(item)
        if path is not None:
            found.append(path)
    return tuple(found)


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _table(raw: object) -> Mapping[str, object]:
    return raw if _is_table(raw) else {}


def load_host_config(path: Path | None = None) -> HostConfig:
    """Load host.toml, or return portable defaults when it is missing or invalid."""
    defaults = HostConfig(fast_tmp=default_fast_tmp())
    source = host_config_path() if path is None else path
    try:
        parsed: object = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return defaults
    if not _is_table(parsed):
        return defaults
    cleanup = _table(parsed.get("cleanup"))
    paths = _table(parsed.get("paths"))
    fast = _path(paths.get("fast_tmp"))
    return HostConfig(
        state_retention_days=_days(
            cleanup.get("state_retention_days"), defaults.state_retention_days
        ),
        host_session_retention_days=_days(
            cleanup.get("host_session_retention_days"),
            defaults.host_session_retention_days,
        ),
        host_sessions=_flag(cleanup.get("host_sessions"), defaults.host_sessions),
        fast_tmp=fast if fast is not None else defaults.fast_tmp,
        projects=_projects(paths.get("projects")),
    )
