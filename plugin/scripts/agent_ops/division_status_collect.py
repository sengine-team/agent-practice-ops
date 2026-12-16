"""Herdr and run-record collectors for all-division status reports."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import division_ready, divisions, divisions_match
from agent_ops.division_ready_active import division_runs as division_runs
from agent_ops.division_ready_active import num_field
from agent_ops.division_status_herdr import collect_herdr_state as collect_herdr_state
from agent_ops.division_status_herdr import dashboard_herdr as dashboard_herdr
from agent_ops.jsontypes import JsonObject, is_list, loads_object

ReadyScope = division_ready.ReadyScope
load_activity_index = division_ready.load_activity_index
ready_work_items = division_ready.ready_work_items

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

RECENT_RUN_WINDOW_SECONDS = 24 * 3600.0
_LIVE_RUN_STATUSES = frozenset({"running", "paused", "wrapping-up", "draining"})


def _run_repo(raw: JsonObject) -> str:
    repo = raw.get("units_repo")
    if isinstance(repo, str) and repo:
        return repo
    repos = raw.get("repos")
    return repos[0] if is_list(repos) and repos and isinstance(repos[0], str) else ""


def _run_division(raw: JsonObject, loaded: Mapping[str, divisions.Division]) -> str:
    if not (repo := _run_repo(raw)):
        return ""
    resolved = divisions_match.resolve_division(Path(repo), loaded)
    return "" if resolved.standalone else resolved.name


def _read_run_record(record: Path) -> JsonObject | None:
    try:
        return loads_object(record.read_text(encoding="utf-8"))
    except OSError:
        return None


def _run_records(root: Path) -> Iterator[tuple[str, JsonObject]]:
    for record in sorted((root / "runs").glob("*/run.json"), reverse=True):
        if (raw := _read_run_record(record)) is not None:
            yield str(raw.get("id") or record.parent.name), raw


def _run_status(raw: JsonObject, observed: bool | None) -> str:
    status = str(raw.get("status") or "unknown")
    if observed or status not in _LIVE_RUN_STATUSES:
        return status
    note = "worker inventory unavailable" if observed is None else "no active worker"
    return f"{status}; {note}"


def collect_runs(
    root: Path,
    loaded: Mapping[str, divisions.Division],
    moment: float,
    live_runs: frozenset[str] | None,
) -> tuple[dict[str, list[str]], dict[str, list[str]], list[str]]:
    """Group live and recent (24h) runs by division."""
    active: dict[str, list[str]] = {}
    recent: dict[str, list[str]] = {}
    ungrouped: list[str] = []
    for rid, raw in _run_records(root):
        status = _run_status(raw, None if live_runs is None else rid in live_runs)
        label = f"{raw.get('title') or raw.get('goal') or rid} [{status}, {rid}]"
        div_name = _run_division(raw, loaded)
        started = num_field(raw.get("started"))
        is_recent = (
            started is not None and moment - started <= RECENT_RUN_WINDOW_SECONDS
        )
        if status in _LIVE_RUN_STATUSES:
            (active.setdefault(div_name, []) if div_name else ungrouped).append(label)
        elif is_recent and div_name:
            recent.setdefault(div_name, []).append(label)
    return active, recent, ungrouped


dashboard_root = divisions.state_path


def dashboard_runs(root: Path, now: float) -> list[JsonObject]:
    loaded = divisions.load_divisions()
    rows: list[JsonObject] = []
    for rid, raw in _run_records(root):
        state = str(raw.get("status") or "unknown")
        started = num_field(raw.get("started"))
        recent = started is not None and now - started <= RECENT_RUN_WINDOW_SECONDS
        if state in _LIVE_RUN_STATUSES or recent:
            rows.append(
                JsonObject(
                    id=rid,
                    label=raw.get("title") or raw.get("goal") or rid,
                    division=_run_division(raw, loaded),
                    repo=Path(_run_repo(raw)).name,
                    state=state,
                )
            )
    return rows
