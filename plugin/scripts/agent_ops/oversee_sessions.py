"""Standing leader session records: start, nudges, idle time, and failed rotations."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.state_reads import object_to_update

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
        raw = loads_object(path.read_text("utf-8")) or JsonObject()
    except OSError:
        return {}
    return _entries(raw)


def _entries(raw: JsonObject) -> dict[str, dict[str, object]]:
    return {k: dict(v) for k, v in raw.items() if isinstance(v, JsonObject)}


def _now(now: float | None) -> float:
    return time.time() if now is None else now


def record_session_start(
    label: str, pane_id: str, *, now: float | None = None, state_dir: Path | None = None
) -> None:
    ts = _now(now)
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
        started=True,
    )


def _starts(entry: Mapping[str, object]) -> int:
    count = entry.get("starts")
    return count if isinstance(count, int) and count >= 0 else 0


def session_starts(label: str) -> int:
    """Return the number of recorded launches for the desk."""
    return _starts(_load_sessions().get(label, {}))


def _update_session(
    label: str,
    changes: Mapping[str, object],
    state_dir: Path | None,
    *,
    started: bool = False,
) -> None:
    path = _sessions_file(state_dir)
    with divisions.file_lock(path):
        # A bad file must not stop the launch or nudge that records it.
        if (raw := object_to_update(path)) is None:
            return
        data = _entries(raw)
        entry = data.setdefault(label, {})
        entry.update(changes)
        if started:
            entry["starts"] = _starts(entry) + 1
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
    data, ts = _load_sessions(state_dir), _now(now)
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
    entry = _load_sessions(state_dir).get(label, {})
    started = entry.get("started_at")
    if not isinstance(started, (int, float)):
        return None, False
    ts = _now(now)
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
    return any(requested_rotation(label, pane_id)) or session_info(label)[1]


def mark_nudged(
    label: str, *, now: float | None = None, state_dir: Path | None = None
) -> None:
    _update_session(label, {"nudged_at": _now(now)}, state_dir)


def record_rotation_request(
    label: str, pane_id: str, kind: str, *, deferred: bool, model: str = ""
) -> None:
    _update_session(
        label,
        {
            "rotation_request": {
                "pane_id": pane_id,
                "kind": kind,
                "model": model,
                "deferred_at": time.time() if deferred else None,
            }
        },
        None,
    )


def _req_str(req: JsonObject, key: str) -> str:
    val = req.get(key)
    return val.strip() if isinstance(val, str) else ""


def requested_rotation(label: str, pane_id: str) -> tuple[str, str]:
    req = _load_sessions().get(label, {}).get("rotation_request")
    if not pane_id or not isinstance(req, JsonObject) or req.get("pane_id") != pane_id:
        return "", ""
    return _req_str(req, "kind"), _req_str(req, "model")


def requested_rotation_kind(label: str, pane_id: str) -> str:
    return requested_rotation(label, pane_id)[0]


def requested_rotation_model(label: str, pane_id: str) -> str:
    return requested_rotation(label, pane_id)[1]


def note_rotate_failure(
    label: str, *, now: float | None = None, state_dir: Path | None = None
) -> None:
    _update_session(label, {"rotate_failed_at": _now(now)}, state_dir)


def rotate_failure_age(
    label: str, *, now: float | None = None, state_dir: Path | None = None
) -> float | None:
    """Seconds since rotation last failed to replace ``label``, or None."""
    failed = _load_sessions(state_dir).get(label, {}).get("rotate_failed_at")
    if not isinstance(failed, (int, float)):
        return None
    return max(0.0, _now(now) - float(failed))
