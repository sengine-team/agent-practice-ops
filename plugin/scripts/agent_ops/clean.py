"""Deterministic cleaner for finished worker panes and stale session files."""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import clean_sessions, divisions, garden_report, interactive, pane_tmp
from agent_ops.commands import Runner, make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

_CLOSEABLE_STATUSES = frozenset({"exited", "stopped"})


@dataclass(frozen=True)
class CleanOptions:
    """Options controlling one deterministic ``agent-ops clean`` sweep."""

    session_age: str = "7d"
    include_done: bool = True
    include_idle: bool = False
    dry_run: bool = False


@dataclass(frozen=True)
class CleanResult:
    """Panes closed, stale sessions pruned, and tmpdirs removed by ``run_clean``."""

    closed_panes: tuple[str, ...]
    pruned_sessions: tuple[Path, ...]
    skipped_errors: tuple[str, ...] = ()
    removed_tmpdirs: tuple[Path, ...] = ()


def configure_clean_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops clean`` flags on ``cmd``."""
    _ = cmd.add_argument("--session-age", default="7d", help="prune old session files")
    _ = cmd.add_argument(
        "--include-done",
        dest="include_done",
        action="store_true",
        default=True,
        help="close unfocused done worker panes (default)",
    )
    _ = cmd.add_argument(
        "--keep-done",
        dest="include_done",
        action="store_false",
        help="keep done worker panes open",
    )
    _ = cmd.add_argument("--include-idle", action="store_true", help="close idle panes")
    _ = cmd.add_argument("--dry-run", action="store_true", help="preview without edits")


def _herdr_rows(herdr: Runner, args: list[str], key: str) -> list[object]:
    res = herdr(args)
    parsed = loads_object(res.stdout) if res.returncode == 0 else None
    result = parsed.get("result") if parsed is not None else None
    rows = result.get(key) if isinstance(result, JsonObject) else None
    return rows if is_list(rows) else []


def _worker_workspace_ids(herdr: Runner) -> set[str]:
    found: set[str] = set()
    for row in _herdr_rows(herdr, ["workspace", "list"], "workspaces"):
        if not isinstance(row, JsonObject):
            continue
        label, ws_id = row.get("label"), row.get("workspace_id")
        if (
            isinstance(label, str)
            and isinstance(ws_id, str)
            and ws_id
            and divisions.is_worker_workspace(label)
        ):
            found.add(ws_id)
    return found


def _pane_is_closeable(
    row: JsonObject, worker_ws: set[str], allowed: frozenset[str]
) -> str:
    ws_id = row.get("workspace_id")
    if not isinstance(ws_id, str) or ws_id not in worker_ws:
        return ""
    if row.get("focused") is True:
        return ""
    status = row.get("agent_status")
    if not isinstance(status, str) or status not in allowed:
        return ""
    pane_id = row.get("pane_id")
    return pane_id if isinstance(pane_id, str) else ""


def _clean_panes(herdr: Runner, opts: CleanOptions) -> tuple[list[str], list[str]]:
    worker_ws = _worker_workspace_ids(herdr)
    if not worker_ws:
        return [], []
    allowed = set(_CLOSEABLE_STATUSES)
    if opts.include_done:
        allowed.add("done")
    if opts.include_idle:
        allowed.add("idle")
    frozen_allowed = frozenset(allowed)
    closed: list[str] = []
    errors: list[str] = []
    for row in _herdr_rows(herdr, ["pane", "list"], "panes"):
        if not isinstance(row, JsonObject):
            continue
        pane_id = _pane_is_closeable(row, worker_ws, frozen_allowed)
        if not pane_id:
            continue
        if opts.dry_run:
            closed.append(pane_id)
            continue
        res = herdr(["pane", "close", pane_id])
        if res.returncode == 0:
            closed.append(pane_id)
        else:
            errors.append(f"{pane_id}: {res.stderr.strip() or res.returncode}")
    return closed, errors


def run_clean(
    opts: CleanOptions | None = None,
    *,
    now: float | None = None,
    runner: Runner | None = None,
    state_dir: Path | None = None,
) -> CleanResult:
    """Close finished worker panes in ``<short>:ao``/legacy workspaces and prune old sessions."""
    cfg = CleanOptions() if opts is None else opts
    moment = time.time() if now is None else now
    cutoff = garden_report.cutoff_time(cfg.session_age, moment)
    herdr = make_runner("herdr") if runner is None else runner
    root = divisions.state_path() if state_dir is None else state_dir
    closed, errors = _clean_panes(herdr, cfg)
    swept = interactive.sweep_interactive_tabs(
        herdr, now=moment, state_dir=root, dry_run=cfg.dry_run
    )
    closed.extend(swept.closed_panes)
    errors.extend(swept.errors)
    pruned = clean_sessions.prune_sessions(root, cutoff, dry_run=cfg.dry_run)
    tmp_opts = pane_tmp.TmpCleanOptions(state_dir=root, dry_run=cfg.dry_run, now=moment)
    tmp_res = pane_tmp.clean_from_herdr(herdr, closed, tmp_opts)
    errors.extend(tmp_res.errors)
    return CleanResult(tuple(closed), tuple(pruned), tuple(errors), tmp_res.removed)


def cmd_clean_args(args: argparse.Namespace) -> int:
    """CLI entry point for ``agent-ops clean``."""
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    opts = CleanOptions(
        session_age=str(getattr(args, "session_age", "7d") or "7d"),
        include_done=bool(getattr(args, "include_done", True)),
        include_idle=bool(getattr(args, "include_idle", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
    )
    try:
        res = run_clean(opts)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    verb = "would close" if opts.dry_run else "closed"
    p_verb = "would prune" if opts.dry_run else "pruned"
    t_verb = "would remove" if opts.dry_run else "removed"
    _ = sys.stdout.write(
        f"clean: {verb} {len(res.closed_panes)} pane(s), "
        f"{p_verb} {len(res.pruned_sessions)} session file(s), "
        f"{t_verb} {len(res.removed_tmpdirs)} tmpdir(s)\n"
    )
    for pane in res.closed_panes:
        _ = sys.stdout.write(f"  pane: {pane}\n")
    for err in res.skipped_errors:
        _ = sys.stderr.write(f"agent-ops clean: failed to close {err}\n")
    return 1 if res.skipped_errors else 0
