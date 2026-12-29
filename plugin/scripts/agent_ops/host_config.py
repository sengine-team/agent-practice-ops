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
SHARED_TMP_ROOT = Path("/tmp/agent-ops")


@dataclass(frozen=True)
class HostConfig:
    state_retention_days: float = DEFAULT_STATE_RETENTION_DAYS
    host_session_retention_days: float = DEFAULT_HOST_SESSION_RETENTION_DAYS
    host_sessions: bool = False
    fast_tmp: Path = Path()
    tmp_root: Path = Path()
    projects: tuple[Path, ...] = ()
    remove_pane_tmp: bool = False


def _account_home() -> Path:
    try:
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError, AttributeError, OSError):
        return Path.home()


def host_config_path() -> Path:
    raw = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(raw) if raw else Path(os.environ.get("HOME") or Path.home()) / ".config"
    return base / "agent-practice" / "host.toml"


def default_fast_tmp(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    for key in ("TMPDIR", "XDG_RUNTIME_DIR"):
        if value := env.get(key, "").strip():
            return Path(value)
    return Path(tempfile.gettempdir())


def default_tmp_root(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    if raw := env.get("AGENT_OPS_TMP_ROOT", "").strip():
        return Path(raw).expanduser()
    override = env.get("AGENT_OPS_STATE_DIR", "").strip()
    xdg = env.get("XDG_STATE_HOME", "").strip()
    live = _account_home() / ".local/state/agent-ops"
    state = (
        Path(override).expanduser()
        if override
        else Path(xdg).expanduser() / "agent-ops"
        if xdg
        else Path.home() / ".local/state/agent-ops"
    )
    pane = state / "pane-tmp"
    return SHARED_TMP_ROOT if state.resolve() == live.resolve() else pane


def _days(raw: object, fallback: float) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return fallback
    value = float(raw)
    return value if value >= 0 else fallback


def _path(raw: object) -> Path | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    return Path(raw).expanduser()


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def load_host_config(path: Path | None = None) -> HostConfig:
    defaults = HostConfig(fast_tmp=default_fast_tmp(), tmp_root=default_tmp_root())
    source = host_config_path() if path is None else path
    try:
        parsed: object = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return defaults
    if not _is_table(parsed):
        return defaults
    cleanup = parsed.get("cleanup")
    paths = parsed.get("paths")
    fast_tmp = parsed.get("fast_tmp")
    cleanup_tbl = cleanup if _is_table(cleanup) else {}
    paths_tbl = paths if _is_table(paths) else {}
    configured_fast = _path(fast_tmp.get("path")) if _is_table(fast_tmp) else None
    fast = configured_fast or _path(paths_tbl.get("fast_tmp"))
    projects_raw = paths_tbl.get("projects")
    found: list[Path] = []
    if is_list(projects_raw):
        found.extend(path for item in projects_raw if (path := _path(item)) is not None)
    host_flag = cleanup_tbl.get("host_sessions")
    return HostConfig(
        state_retention_days=_days(
            cleanup_tbl.get("state_retention_days"), defaults.state_retention_days
        ),
        host_session_retention_days=_days(
            cleanup_tbl.get("host_session_retention_days"),
            defaults.host_session_retention_days,
        ),
        host_sessions=host_flag if isinstance(host_flag, bool) else False,
        fast_tmp=fast or defaults.fast_tmp,
        tmp_root=(fast / "agent-ops") if fast is not None else defaults.tmp_root,
        projects=tuple(found),
        remove_pane_tmp=cleanup_tbl.get("remove_pane_tmp") is True,
    )
