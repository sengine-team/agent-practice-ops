"""Standing leader session records: start, nudges, idle time, and failed rotations."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping


def _sessions_file(state_dir: Path | None = None) -> Path:
    if state_dir is None:
        direct = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
        state_dir = Path(direct).expanduser() if direct else divisions.state_path()
    return state_dir / "oversee-sessions.json"


def _load_sessions(state_dir: Path | None = None) -> dict[str, dict[str, object]]:
    path = _sessions_file(state_dir)
    try:
        raw = loads_object(path.read_text("utf-8")) if path.is_file() else None
    except OSError:
        return {}
    if raw is None:
        return {}
    return {k: dict(v) for k, v in raw.items() if isinstance(v, JsonObject)}


def record_session_start(
    label: str, pane_id: str, *, now: float | None = None, state_dir: Path | None = None
) -> None:
    ts = time.time() if now is None else now
    _update_session(
        label,
        {
            "pane_id": pane_id,
            "started_at": ts,
            "nudged_at": None,
            "active_at": ts,
            "activity_key": "",
            "rotate_failed_at": None,
            "rotation_request": None,
        },
        state_dir,
    )


def _update_session(
    label: str, changes: Mapping[str, object], state_dir: Path | None
) -> None:
    path = _sessions_file(state_dir)
    with divisions.file_lock(path):
        data = _load_sessions(state_dir)
        data.setdefault(label, {}).update(changes)
        divisions.atomic_write(path, json.dumps(data, indent=2) + "\n")


def idle_seconds(
    label: str,
    activity_key: str,
    *,
    resting: bool,
    now: float | None = None,
    state_dir: Path | None = None,
) -> float:
    """Return how long ``label`` has sat unchanged and resting, recording any activity.

    ``activity_key`` names the leader's observed state, such as its Herdr status and
    state-change sequence. A new key, or a leader that is not resting, restarts the clock.
    """
    data, ts = _load_sessions(state_dir), time.time() if now is None else now
    entry = data.setdefault(label, {})
    since = entry.get("active_at")
    if (
        resting
        and entry.get("activity_key") == activity_key
        and isinstance(since, (int, float))
    ):
        return max(0.0, ts - float(since))
    _update_session(label, {"active_at": ts, "activity_key": activity_key}, state_dir)
    return 0.0


def session_info(
    label: str, *, now: float | None = None, state_dir: Path | None = None
) -> tuple[float | None, bool]:
    entry = _load_sessions(state_dir).get(label)
    started = entry.get("started_at") if entry is not None else None
    if not isinstance(started, (int, float)) or entry is None:
        return None, False
    ts = time.time() if now is None else now
    return max(0.0, ts - float(started)), entry.get("nudged_at") is not None


def session_started_at(
    label: str, *, pane_id: str = "", state_dir: Path | None = None
) -> float | None:
    """Read the current leader's start time, optionally matching its Herdr pane."""
    sessions = _load_sessions(state_dir)
    entry = sessions.get(label)
    if (entry is None or "started_at" not in entry) and label.endswith(":ovr"):
        entry = sessions.get(f"ovr:{label[:-4]}")
    if entry is None or (pane_id and entry.get("pane_id") != pane_id):
        return None
    started = entry.get("started_at")
    return float(started) if isinstance(started, (int, float)) else None


def rotation_requested(label: str, pane_id: str) -> bool:
    """Whether ``label`` on ``pane_id`` was nudged or has a pending rotation request."""
    if session_started_at(label, pane_id=pane_id) is None:
        return False
    return bool(requested_rotation_kind(label, pane_id)) or session_info(label)[1]


def mark_nudged(
    label: str, *, now: float | None = None, state_dir: Path | None = None
) -> None:
    ts = time.time() if now is None else now
    _update_session(label, {"nudged_at": ts}, state_dir)


def record_rotation_request(
    label: str, pane_id: str, kind: str, *, deferred: bool
) -> None:
    _update_session(
        label,
        {
            "rotation_request": {
                "pane_id": pane_id,
                "kind": kind,
                "deferred_at": time.time() if deferred else None,
            }
        },
        None,
    )


def requested_rotation_kind(label: str, pane_id: str) -> str:
    request = _load_sessions().get(label, {}).get("rotation_request")
    if not isinstance(request, JsonObject) or request.get("pane_id") != pane_id:
        return ""
    kind = request.get("kind")
    return kind if isinstance(kind, str) else ""


def note_rotate_failure(
    label: str, *, now: float | None = None, state_dir: Path | None = None
) -> None:
    ts = time.time() if now is None else now
    _update_session(label, {"rotate_failed_at": ts}, state_dir)


def rotate_failure_age(
    label: str, *, now: float | None = None, state_dir: Path | None = None
) -> float | None:
    """Seconds since rotation last failed to replace ``label``, or None."""
    entry = _load_sessions(state_dir).get(label)
    failed = entry.get("rotate_failed_at") if entry is not None else None
    if not isinstance(failed, (int, float)):
        return None
    return max(0.0, (time.time() if now is None else now) - float(failed))
