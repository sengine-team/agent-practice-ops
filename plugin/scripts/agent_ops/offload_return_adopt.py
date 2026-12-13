"""Adopt a remote dispatch that started before this machine tracked it."""

from __future__ import annotations

import time
from pathlib import Path

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.offload_return import RemoteDispatch, remember
from agent_ops.offload_return_collect import collect


def adopt(
    dispatch_id: str,
    host: tuple[str, str, str, str],
    state_dir: Path | None = None,
) -> RemoteDispatch:
    """Track an earlier remote dispatch from ``dispatches/<id>.json`` so it returns.

    ``host`` is ``(name, ssh_host, workspace_root, repo_root)`` from host.toml.
    """
    name, ssh_host, workspace, repo_root = host
    raw = _launch_record(dispatch_id, state_dir)

    def text(key: str) -> str:
        value = raw.get(key)
        return value if isinstance(value, str) else ""

    if not text("repo") or text("machine") != name:
        raise ValueError(f"no dispatch record for {dispatch_id} on {name!r}")
    root = workspace or f"{repo_root.rstrip('/')}/{Path(text('repo')).name}/.worktrees"
    rec = RemoteDispatch(
        dispatch_id,
        text("division"),
        text("repo"),
        text("mode"),
        name,
        ssh_host,
        f"{root.rstrip('/')}/dispatch-{dispatch_id}",
        text("agent"),
        created_at=time.time(),
    )
    remember(rec, state_dir)
    return rec


def _launch_record(dispatch_id: str, state_dir: Path | None) -> JsonObject:
    root = divisions.state_path() if state_dir is None else state_dir
    path = root / "dispatches" / f"{dispatch_id}.json"
    try:
        return loads_object(path.read_text(encoding="utf-8")) or JsonObject()
    except (OSError, UnicodeError):
        return JsonObject()


def recorded_machine(dispatch_id: str, state_dir: Path | None = None) -> str:
    """Return the offload host name a dispatch launched on, or empty."""
    value = _launch_record(dispatch_id, state_dir).get("machine")
    return value if isinstance(value, str) else ""


def adopt_and_collect(
    dispatch_id: str, hosts: list[tuple[str, str, str, str]]
) -> list[str]:
    """Adopt ``dispatch_id`` from whichever configured host it ran on, then collect."""
    machine = recorded_machine(dispatch_id)
    host = next((h for h in hosts if h[0] == machine), None)
    if host is None:
        raise ValueError(f"{dispatch_id} did not run on a configured offload host")
    _ = adopt(dispatch_id, host)
    return collect() or [f"tracking {dispatch_id}; nothing to return yet"]
