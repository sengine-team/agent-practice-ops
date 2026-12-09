"""Stuck-handoff scanner for garden escalation."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from agent_ops.jsontypes import JsonObject, is_list

STUCK_HANDOFF_SECONDS = 1800.0


def resolve_state_dir(state_dir: Path | None = None) -> Path:
    """Return explicit ``state_dir``, ``AGENT_OPS_STATE_DIR``, or XDG state dir."""
    if state_dir is not None:
        return state_dir
    direct = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    if direct:
        return Path(direct).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    return (
        Path(xdg).expanduser() / "agent-ops"
        if xdg
        else Path.home() / ".local" / "state" / "agent-ops"
    )


def _stuck_finding(entry: JsonObject, moment: float, max_age_s: float) -> str | None:
    if entry.get("done") is not None or entry.get("delivered") is not None:
        return None
    created = entry.get("created")
    if (
        isinstance(created, bool)
        or not isinstance(created, (int, float))
        or moment - float(created) < max_age_s
    ):
        return None
    hid, div, title = entry.get("id"), entry.get("division"), entry.get("title")
    if isinstance(hid, str) and isinstance(div, str) and isinstance(title, str):
        return f"handoff: stuck >30m [{div}] {hid} — {title}"
    return None


def scan_stuck_handoffs(
    state_dir: Path | None = None,
    *,
    now: float | None = None,
    max_age_s: float = STUCK_HANDOFF_SECONDS,
) -> list[str]:
    """Return garden findings for undelivered handoffs older than ``max_age_s``."""
    moment = time.time() if now is None else now
    folder = resolve_state_dir(state_dir) / "handoffs"
    if not folder.is_dir():
        return []
    findings: list[str] = []
    for path in sorted(folder.glob("*.json")):
        try:
            raw: object = json.loads(
                path.read_text(encoding="utf-8"), object_pairs_hook=JsonObject
            )
        except (OSError, ValueError):
            continue
        if is_list(raw):
            findings.extend(
                found
                for entry in raw
                if isinstance(entry, JsonObject)
                and (found := _stuck_finding(entry, moment, max_age_s)) is not None
            )
    return findings
