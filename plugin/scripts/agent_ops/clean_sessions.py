"""Prune stale ended/unbound session files from ``agent-ops`` state."""

from __future__ import annotations

from contextlib import nullcontext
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


def classify_workspaces(herdr: Runner) -> tuple[dict[str, str], dict[str, str]] | None:
    """Partition Herdr workspace labels by worker and standing desk IDs."""
    rows = interactive_store.herdr_rows(herdr, ["workspace", "list"], "workspaces")
    if rows is None:
        return None
    worker_ws, oversee_ws = dict[str, str](), dict[str, str]()
    for row in rows:
        ws_id, lbl = _field(row, "workspace_id"), _field(row, "label")
        if ws_id and divisions.is_worker_workspace(lbl):
            worker_ws[ws_id] = lbl
        elif ws_id and divisions.is_oversee_workspace(lbl):
            oversee_ws[ws_id] = lbl
    return worker_ws, oversee_ws


def _is_int_row(
    row: JsonObject, pid: str, tabs: Mapping[str, str], int_panes: frozenset[str]
) -> bool:
    lbls = (
        tabs.get(_field(row, "tab_id"), ""),
        _field(row, "tab_label"),
        _field(row, "label"),
    )
    return pid in int_panes or any(divisions.is_interactive_label(x) for x in lbls)


def _keep_sleeping(
    rows: list[tuple[JsonObject, str]], tab_labels: Mapping[str, str], ws_label: str
) -> str:
    focused = next((pid for row, pid in rows if row.get("focused") is True), "")
    labeled = next(
        (pid for row, pid in rows if tab_labels.get(_field(row, "tab_id")) == ws_label),
        "",
    )
    return focused or labeled or rows[-1][1]


def stale_oversee_pane_ids(
    pane_rows: list[JsonObject],
    oversee_ws: Mapping[str, str],
    tabs: Mapping[str, str],
    agents: Mapping[str, JsonObject],
    int_panes: frozenset[str],
) -> list[str]:
    """Return unfocused agent-less stale/bare-shell pane IDs inside oversee workspaces."""
    by_ws: dict[str, list[tuple[JsonObject, str]]] = {}
    for row in pane_rows:
        ws_id, pid = _field(row, "workspace_id"), _field(row, "pane_id")
        if ws_id in oversee_ws and pid and not _is_int_row(row, pid, tabs, int_panes):
            by_ws.setdefault(ws_id, []).append((row, pid))
    out: list[str] = []
    for ws_id, rows in by_ws.items():
        if len(rows) <= 1:
            continue
        has_live = any(pid in agents for _, pid in rows)
        keep_id = "" if has_live else _keep_sleeping(rows, tabs, oversee_ws[ws_id])
        out.extend(
            pid
            for r, pid in rows
            if pid != keep_id
            and pid not in agents
            and r.get("focused") is not True
            and _field(r, "agent_status").strip().lower() in _STALE_SHELL_STATUSES
        )
    return out


def read_obj(path: Path) -> JsonObject | None:
    """Read a JSON object from ``path``, or ``None`` if unreadable."""
    try:
        return loads_object(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def _live_run_ids(state_dir: Path) -> set[str]:
    runs = state_dir / "runs"
    paths = runs.glob("*/run.json") if runs.is_dir() else ()
    return {
        rid
        for p in paths
        if (raw := read_obj(p))
        and (rid := _field(raw, "id"))
        and raw.get("status") in LIVE_RUN_STATUSES
    }


def _session_mtime_stale(path: Path, cutoff: float) -> bool:
    try:
        return path.stat().st_mtime < cutoff
    except OSError:
        return False


def _prune_one_session(
    path: Path, cutoff: float, live_runs: set[str], *, dry_run: bool
) -> bool:
    if not _session_mtime_stale(path, cutoff):
        return False
    with nullcontext() if dry_run else divisions.file_lock(path):
        if not _session_mtime_stale(path, cutoff):
            return False
        raw = read_obj(path)
        if raw and _field(raw, "run_id") in live_runs:
            return False
        if not dry_run:
            path.unlink(missing_ok=True)
        return True


def prune_sessions(state_dir: Path, cutoff: float, *, dry_run: bool) -> list[Path]:
    """Delete session JSON files older than ``cutoff`` that belong to no live run."""
    if not (sessions_dir := state_dir / "sessions").is_dir():
        return []
    live_runs = _live_run_ids(state_dir)
    return [
        p
        for p in sorted(sessions_dir.glob("*.json"))
        if _prune_one_session(p, cutoff, live_runs, dry_run=dry_run)
    ]
