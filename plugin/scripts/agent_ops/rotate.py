"""Session-age tracking and 2h/4h idle rotation helpers for standing overseers."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, prompts, rotate_herdr
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.commands import Runner

IDLE_ROTATE_SECONDS = 2 * 3600
HARD_NUDGE_SECONDS = 4 * 3600
_ROTATABLE_STATUSES: frozenset[str] = frozenset({"idle", "done"})
_FORCE_ROTATABLE_STATUSES: frozenset[str] = frozenset(
    {"idle", "done", "blocked", "unknown"}
)


_PROJECTS_ROOT = Path("/mnt/work/projects")


def default_cwd(cwd: str | None, div: divisions.Division | None = None) -> str:
    """Resolve the default working directory for an overseer workspace."""
    if cwd:
        return cwd
    if div is not None and div.cwd is not None:
        return str(div.cwd)
    if div is not None and div.repos:
        return str(div.repos[0])
    return str(_PROJECTS_ROOT) if _PROJECTS_ROOT.is_dir() else str(Path.cwd())


def _sessions_file(state_dir: Path | None = None) -> Path:
    return prompts.state_root(state_dir) / "oversee-sessions.json"


def _load_sessions(state_dir: Path | None = None) -> dict[str, dict[str, object]]:
    path = _sessions_file(state_dir)
    if not path.is_file():
        return {}
    try:
        raw = loads_object(path.read_text(encoding="utf-8"))
    except OSError:
        return {}
    if raw is None:
        return {}
    return {k: dict(v) for k, v in raw.items() if isinstance(v, JsonObject)}


def record_session_start(
    label: str,
    pane_id: str,
    *,
    now: float | None = None,
    state_dir: Path | None = None,
) -> None:
    """Record when an overseer session started so 2h/4h rotation can age it."""
    data = _load_sessions(state_dir)
    ts = time.time() if now is None else now
    data[label] = {"pane_id": pane_id, "started_at": ts, "nudged_at": None}
    prompts.atomic_write(_sessions_file(state_dir), json.dumps(data, indent=2) + "\n")


def session_info(
    label: str, *, now: float | None = None, state_dir: Path | None = None
) -> tuple[float | None, bool]:
    """Return ``(age_seconds, already_nudged)`` for ``label``."""
    entry = _load_sessions(state_dir).get(label)
    if entry is None:
        return None, False
    started = entry.get("started_at")
    if not isinstance(started, (int, float)):
        return None, False
    ts = time.time() if now is None else now
    return max(0.0, ts - float(started)), entry.get("nudged_at") is not None


def mark_nudged(
    label: str, *, now: float | None = None, state_dir: Path | None = None
) -> None:
    """Mark that ``label`` has already received its 4-hour handoff nudge."""
    data = _load_sessions(state_dir)
    entry = data.setdefault(label, {})
    entry["nudged_at"] = time.time() if now is None else now
    prompts.atomic_write(_sessions_file(state_dir), json.dumps(data, indent=2) + "\n")


def rotation_action(
    status: str,
    age_s: float | None,
    nudged: bool,
    *,
    force: bool = False,
) -> str:
    """Decide ``rotate``, ``nudge``, or ``skip`` for one standing overseer."""
    if force:
        return "rotate" if status in _FORCE_ROTATABLE_STATUSES else "skip"
    if status in _ROTATABLE_STATUSES:
        return "rotate" if age_s is None or age_s >= IDLE_ROTATE_SECONDS else "skip"
    if (
        status == "working"
        and age_s is not None
        and age_s >= HARD_NUDGE_SECONDS
        and not nudged
    ):
        return "nudge"
    return "skip"


def rotate_labels(
    configured: Mapping[str, divisions.Division],
    division: str | None = None,
) -> list[tuple[str | None, str]]:
    """Return ``[(division_arg, workspace_label), ...]`` in rotation order."""
    if division:
        matched = divisions.find_division(division, configured)
        if matched is None:
            return [(division, f"ovr:{division}")]
        return [(matched.short, divisions.workspace_label(matched))]
    items: list[tuple[str | None, str]] = [(None, "oversee")]
    items.extend(
        (div.short, divisions.workspace_label(div)) for div in configured.values()
    )
    return items


def run_rotation(
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    division: str | None,
    *,
    force: bool,
    relaunch: Callable[[str | None, str], tuple[str, str]],
) -> list[str]:
    """Rotate idle/done overseers (>=2h) and nudge working ones (>=4h)."""
    ws_map = rotate_herdr.workspace_status_map(runner)
    lines: list[str] = []
    for div_arg, label in rotate_labels(configured, division):
        if label not in ws_map:
            continue
        ws_id, status = ws_map[label]
        age_s, nudged = session_info(label)
        action = rotation_action(status, age_s, nudged, force=force)
        if action == "nudge":
            agent_name = "oversee" if div_arg is None else f"ovr-{div_arg}"
            _ = runner(
                ["agent", "prompt", agent_name, prompts.handoff_nudge_text(agent_name)]
            )
            mark_nudged(label)
            lines.append(f"nudged {label} (working >=4h)")
            continue
        if action != "rotate":
            lines.append(f"skipped {label} ({status})")
            continue
        old_panes = rotate_herdr.list_workspace_panes(runner, ws_id)
        try:
            chosen_kind, new_pane = relaunch(div_arg, ws_id)
        except RuntimeError as exc:
            lines.append(f"failed {label}: {exc}")
            continue
        rotate_herdr.close_panes(runner, [p for p in old_panes if p != new_pane])
        lines.append(f"rotated {label} -> {chosen_kind} ({new_pane})")
    return lines
