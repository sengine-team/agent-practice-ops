"""Prune stale ended/unbound session files from ``agent-ops`` state."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions, interactive_store
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.commands import Runner

LIVE_RUN_STATUSES = frozenset({"running", "paused", "draining", "wrapping-up"})
_STALE_SHELL_STATUSES = frozenset({"", "unknown", "exited", "stopped"})
_field = interactive_store.str_field


def classify_workspaces(
    herdr: Runner,
) -> tuple[frozenset[str], dict[str, str]] | None:
    """Partition Herdr workspaces into worker IDs and ``{oversee_id: label}``."""
    rows = interactive_store.herdr_rows(herdr, ["workspace", "list"], "workspaces")
    if rows is None:
        return None
    worker_ws: set[str] = set()
    oversee_ws: dict[str, str] = {}
    for row in rows:
        ws_id, lbl = _field(row, "workspace_id"), _field(row, "label")
        if not ws_id:
            continue
        if divisions.is_worker_workspace(lbl):
            worker_ws.add(ws_id)
        elif divisions.is_oversee_workspace(lbl):
            oversee_ws[ws_id] = lbl
    return frozenset(worker_ws), oversee_ws


def _is_int_row(
    row: JsonObject,
    pid: str,
    tab_labels: Mapping[str, str],
    interactive_panes: frozenset[str],
) -> bool:
    pfx = interactive_store.INTERACTIVE_PREFIX
    lbls = (
        tab_labels.get(_field(row, "tab_id"), ""),
        _field(row, "tab_label"),
        _field(row, "label"),
    )
    return pid in interactive_panes or any(lbl.startswith(pfx) for lbl in lbls)


def _keep_sleeping(
    rows: list[tuple[JsonObject, str]], tab_labels: Mapping[str, str], ws_label: str
) -> str:
    for row, pid in rows:
        if row.get("focused") is True:
            return pid
    for row, pid in rows:
        if tab_labels.get(_field(row, "tab_id"), "") == ws_label:
            return pid
    return rows[-1][1]


def stale_oversee_pane_ids(
    pane_rows: list[JsonObject],
    oversee_ws: Mapping[str, str],
    tab_labels: Mapping[str, str],
    agents_by_pane: Mapping[str, JsonObject],
    interactive_panes: frozenset[str],
) -> list[str]:
    """Return unfocused agent-less stale/bare-shell pane IDs inside oversee workspaces."""
    by_ws: dict[str, list[tuple[JsonObject, str]]] = {}
    for row in pane_rows:
        ws_id, pid = _field(row, "workspace_id"), _field(row, "pane_id")
        if (
            ws_id in oversee_ws
            and pid
            and not _is_int_row(row, pid, tab_labels, interactive_panes)
        ):
            by_ws.setdefault(ws_id, []).append((row, pid))
    out: list[str] = []
    for ws_id, rows in by_ws.items():
        if len(rows) <= 1:
            continue
        has_live = any(pid in agents_by_pane for _, pid in rows)
        keep_id = (
            "" if has_live else _keep_sleeping(rows, tab_labels, oversee_ws[ws_id])
        )
        out.extend(
            pid
            for row, pid in rows
            if pid != keep_id
            and pid not in agents_by_pane
            and row.get("focused") is not True
            and _field(row, "agent_status").strip().lower() in _STALE_SHELL_STATUSES
        )
    return out


def _live_run_ids(state_dir: Path) -> set[str]:
    runs_dir = state_dir / "runs"
    if not runs_dir.is_dir():
        return set()
    live: set[str] = set()
    for path in runs_dir.glob("*/run.json"):
        try:
            raw = loads_object(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        rid = _field(raw, "id") if raw is not None else ""
        if rid and raw is not None and raw.get("status") in LIVE_RUN_STATUSES:
            live.add(rid)
    return live


def _session_run_id(path: Path) -> str:
    try:
        raw = loads_object(path.read_text(encoding="utf-8"))
    except OSError:
        return ""
    return _field(raw, "run_id") if raw is not None else ""


def prune_sessions(state_dir: Path, cutoff: float, *, dry_run: bool) -> list[Path]:
    """Delete session JSON files older than ``cutoff`` that belong to no live run."""
    sessions_dir = state_dir / "sessions"
    if not sessions_dir.is_dir():
        return []
    live_runs = _live_run_ids(state_dir)
    pruned: list[Path] = []
    for path in sorted(sessions_dir.glob("*.json")):
        with divisions.file_lock(path):
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime >= cutoff:
                continue
            run_id = _session_run_id(path)
            if run_id and run_id in live_runs:
                continue
            if not dry_run:
                path.unlink(missing_ok=True)
            pruned.append(path)
    return pruned
