"""Read run-unit status, latest spawned pane, and merge state for ``agent-ops clean``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import clean_sessions, interactive_store, pane_tmp
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner

FINISHED_STATUSES = frozenset({"done", "exited", "stopped"})


def field(row: JsonObject | None, key: str) -> str:
    """Return a string field from ``row``, or empty string when missing."""
    return interactive_store.str_field(row, key) if row is not None else ""


_field = field


class WorktreePanes(NamedTuple):
    """Worker panes, working pane IDs, and newest pane ID for one live run worktree."""

    panes: frozenset[str] = frozenset()
    working: frozenset[str] = frozenset()
    newest: str = ""


def pane_status(pane: JsonObject, ag: JsonObject | None) -> str:
    """Return normalized lower-case agent status from a pane or agent row."""
    return (_field(pane, "agent_status") or _field(ag, "agent_status")).strip().lower()


def pane_seq(pane: JsonObject, ag: JsonObject | None) -> int:
    """Return the pane's Herdr sequence number, or ``-1`` when absent."""
    for row in filter(None, (ag, pane)):
        for k in ("state_change_seq", "completion_seq"):
            if isinstance(v := row.get(k), int) and not isinstance(v, bool):
                return v
    return -1


def live_run_target(
    raw_path: str, live_runs: frozenset[str]
) -> tuple[Path, str, str] | None:
    """Parse ``(worktree, run_id, unit_id)`` for a path inside a live run worktree."""
    parts = Path(raw_path.removesuffix(" (deleted)")).parts
    idx = parts.index(".worktrees") if ".worktrees" in parts else -1
    if idx < 0 or idx + 1 >= len(parts):
        return None
    wt, entry = Path(*parts[: idx + 2]), parts[idx + 1]
    for rid in sorted(live_runs, key=len, reverse=True):
        if entry == (pfx := f"run-{rid}") or entry.startswith(f"{pfx}-"):
            return wt, rid, entry.removeprefix(pfx).lstrip("-")
    return None


def _valid_merge(entry: JsonObject, plan_sha: str) -> bool:
    if not _field(entry, "commit"):
        return False
    if "target_ref" not in entry:
        return True
    ok = bool(plan_sha) and _field(entry, "plan_sha") == plan_sha
    return ok and _field(entry, "target_ref").startswith("refs/heads/")


def _read_ledger(store: Path, unit_id: str, plan_sha: str) -> tuple[str, bool]:
    try:
        lines = (store / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return "", False
    latest, merged = "", False
    for line in lines:
        entry = loads_object(line)
        if entry is None or _field(entry, "unit") != unit_id:
            continue
        kind = _field(entry, "kind")
        if kind in ("spawn", "spawn-resumed"):
            latest = _field(entry, "pane") or latest
        elif kind in ("blocked", "consult-block"):
            merged = False
        elif kind == "merged":
            merged = _valid_merge(entry, plan_sha) or merged
    return latest, merged


def _find_unit(obj: JsonObject | None, unit_id: str) -> JsonObject | None:
    rows = obj.get("units") if obj is not None else None
    for r in rows if is_list(rows) else ():
        if isinstance(r, JsonObject) and _field(r, "id") == unit_id:
            return r
    return None


def unit_state(
    state_dir: Path, store: Path, run_id: str, unit_id: str
) -> tuple[str, str, bool]:
    """Return ``(status, latest_spawn_pane, merged)`` for ``unit_id``."""
    u_row = _find_unit(clean_sessions.read_obj(store / "units.json"), unit_id)
    status = _field(u_row, "status")
    app = clean_sessions.read_obj(state_dir / "runs" / run_id / "approval.json")
    latest, merged = _read_ledger(store, unit_id, _field(app, "plan_sha"))
    ok = merged and u_row is not None and status not in ("claimed", "blocked")
    return status, latest, ok


def clean_tmp_with_snap(
    herdr: Runner,
    panes: Sequence[JsonObject] | None,
    loc: tuple[str, ...],
    t_opt: pane_tmp.TmpCleanOptions,
) -> pane_tmp.TmpCleanResult:
    """Clean pane tmpdirs reusing ``panes`` when available."""
    if panes is None:
        return pane_tmp.clean_from_herdr(herdr, loc, t_opt)
    live_ids = {_field(r, "pane_id") for r in panes} - {"", *loc}
    return pane_tmp.clean_pane_tmpdirs(live_ids, t_opt)
