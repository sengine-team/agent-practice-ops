"""Sidecar directories for upstream/third-party repos we do not own."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Mapping


def xdg_path(env_var: str, fallback: tuple[str, ...]) -> Path:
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
            else xdg_path("XDG_STATE_HOME", (".local", "state")) / "sidecars" / name
        )
        found[name] = Sidecar(name, Path(repo_raw).expanduser(), sidecar_dir)
    return found


def load_sidecars(target: Path | None = None) -> dict[str, Sidecar]:
    """Load configured sidecars from ``config.toml``."""
    source = (
        xdg_path("XDG_CONFIG_HOME", (".config",)) / "config.toml"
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


def is_chat_session(environ: Mapping[str, str]) -> bool:
    """Return whether ``environ`` belongs to an attended owner chat session."""
    return bool(
        environ.get("AGENT_OPS_CHAT_SUBJECT", "").strip()
        and not environ.get("AGENT_RUNS_UNIT")
    )


def require_orchestrator(
    environ: Mapping[str, str], *, allow_chat: bool = False
) -> str | None:
    """Return an error string if the caller is a worker or chat session, else ``None``."""
    if is_chat_session(environ):
        return (
            None
            if allow_chat
            else "owner chat sessions cannot run orchestration commands; "
            "route work with `agent-ops handoff add`"
        )
    if environ.get("AGENT_RUNS_UNIT") or environ.get("AGENT_OPS_DISPATCH_ID"):
        return "worker sessions cannot run orchestration commands"
    mode = (
        environ.get("AGENT_OPS_MODE") or environ.get("AGENT_RUNS_MODE") or ""
    ).strip()
    return (
        f"mode {mode!r} cannot run orchestration commands"
        if mode and mode not in ("route", "oversee")
        else None
    )


def readonly_dispatch_reason(
    environ: Mapping[str, str],
    is_shell: bool,
    command: str,
    writes: tuple[str, ...],
) -> str:
    """Return a deny reason if a read-only dispatched worker tries to mutate."""
    mode = (
        environ.get("AGENT_OPS_MODE") or environ.get("AGENT_RUNS_MODE") or ""
    ).strip()
    if mode not in ("research", "review", "investigate"):
        return ""
    if writes:
        return f"Dispatched `{mode}` worker is read-only and may not write files."
    if is_shell and any(
        tok in command for tok in ("git commit", "git push", "rm -", "mv ", "cp ")
    ):
        return f"Dispatched `{mode}` worker is read-only and may not run mutating shell commands."
    return ""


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
