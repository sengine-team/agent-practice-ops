"""Cleanup protection."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from agent_ops import paths
from agent_ops.jsontypes import JsonObject, is_list

_KEEP_WT = frozenset({"active", "conflict"})


def cleanup_state_dir(explicit: Path | None = None) -> Path:
    override = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return explicit if explicit is not None else paths.state_dir()


@dataclass
class DispatchSnapshot:
    """Reuse decoded IDs only for byte-identical ledgers in one reaping pass."""

    content: bytes | None = None
    ids: frozenset[str] | None = None


def protected_dispatch_ids(
    state_dir: Path, snapshot: DispatchSnapshot | None = None
) -> frozenset[str] | None:
    """Read under each repository lock, even when the last decode can be reused."""
    path = state_dir / "dispatch-worktrees.json"
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return frozenset()
    except OSError:
        return None
    if snapshot is not None and snapshot.content == content:
        return snapshot.ids
    try:
        raw: object = json.loads(content.decode("utf-8"), object_pairs_hook=JsonObject)
    except (UnicodeError, json.JSONDecodeError):
        return None
    ids = protected_ids(raw)
    if snapshot is not None:
        snapshot.content, snapshot.ids = content, ids
    return ids


def protected_ids(raw: object) -> frozenset[str] | None:
    if not is_list(raw):
        return None
    return frozenset(
        dispatch_id
        for row in raw
        if isinstance(row, JsonObject)
        and isinstance(dispatch_id := row.get("dispatch_id"), str)
        and (row.get("status") in _KEEP_WT or not isinstance(row.get("status"), str))
    )
