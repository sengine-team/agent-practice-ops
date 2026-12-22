"""Offload return store."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from pathlib import Path


_STORE = "offload-returns.json"


@dataclass(frozen=True)
class RemoteDispatch:
    """One dispatch that runs on an offload host, as this machine tracks it."""

    dispatch_id: str
    division: str
    repo: str
    mode: str
    host: str
    ssh_host: str
    remote_path: str
    agent: str = ""
    base_commit: str = ""
    created_at: float = 0.0
    relayed: tuple[str, ...] = ()
    status: str = "active"
    detail: str = ""
    scope: str = ""
    design: str = ""


def store(state_dir: Path | None) -> Path:
    return (divisions.state_path() if state_dir is None else state_dir) / _STORE


def decode(row: JsonObject) -> RemoteDispatch | None:
    keys = ("dispatch_id", "division", "repo", "mode", "host", "ssh_host")
    texts = [row.get(k) for k in (*keys, "remote_path", "agent", "base_commit")]
    texts += [row.get("status", "active"), row.get("detail", "")]
    plan = [v if isinstance(v := row.get(k), str) else "" for k in ("scope", "design")]
    created, relayed = row.get("created_at", 0.0), row.get("relayed", [])
    if isinstance(created, bool) or not isinstance(created, int | float):
        return None
    if not is_list(relayed) or not all(isinstance(t, str) for t in texts):
        return None
    did, div, repo, mode, host, ssh, path, agent, base, status, detail = map(str, texts)
    ids = tuple(i for i in relayed if isinstance(i, str))
    rec = RemoteDispatch(did, div, repo, mode, host, ssh, path, agent, base)
    return replace(
        rec,
        created_at=float(created),
        relayed=ids,
        status=status,
        detail=detail,
        scope=plan[0],
        design=plan[1],
    )


def load(state_dir: Path | None = None) -> list[RemoteDispatch]:
    """Return every tracked remote dispatch."""
    rows = divisions.read_json_list(store(state_dir))
    return [rec for row in rows if (rec := decode(row)) is not None]
