"""CLI argument parser and entry point for ``agent-ops clean``."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

from agent_ops import clean, cleanup, divisions

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


def configure_clean_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops clean`` flags on ``cmd``."""
    cmd.description = "Clean worker panes and prune stale session records."
    add = cmd.add_argument
    _ = add("--session-age", default="7d", help="prune old session files")
    _ = add("--include-done", dest="include_done", action="store_true", default=True)
    _ = add("--keep-done", dest="include_done", action="store_false")
    _ = add("--include-idle", action="store_true", help="close idle worker panes")
    _ = add("--idle-grace", default=clean.DEFAULT_IDLE_GRACE, help="idle grace (10m)")
    _ = add("--nudge-grace", default=clean.DEFAULT_NUDGE_GRACE, help="nudge grace")
    _ = add("--dry-run", action="store_true", help="preview without edits")
    _ = add("--shutdown-all", action="store_true", help="close all, restart oversee")
    cleanup.configure_flags(cmd)
    _ = add("--force", action="store_true", help="skip receipt holds")


def _report_clean(opts: clean.CleanOptions, res: clean.CleanResult) -> int:
    v, pv, tv = (
        ("would close", "would prune", "would remove")
        if opts.dry_run
        else ("closed", "pruned", "removed")
    )
    out = sys.stdout.write
    _ = out(
        f"clean: {v} {len(res.closed_panes)} pane(s), skipped {len(res.held_panes)} pane(s), "
        f"{pv} {len(res.pruned_sessions)} session file(s), {tv} {len(res.removed_tmpdirs)} tmpdir(s)\n"
    )
    skipped = res.held_lines or tuple(f"skipped {p}" for p in res.held_panes)
    for line in (*res.closure_lines, *res.dirty_lines, *skipped):
        _ = out(f"clean: {line}\n")
    for pane in res.nudged_panes:
        _ = out(f"  queued a reminder to commit or file a brief: {pane}\n")
    if res.cleanup is not None:
        _ = out(f"clean: {res.cleanup.summary_line()}\n")
    for err in res.skipped_errors:
        _ = sys.stderr.write(f"agent-ops clean: failed: {err}\n")
    return 1 if res.skipped_errors else 0


def _build_clean_opts(args: argparse.Namespace) -> clean.CleanOptions:
    """Build ``CleanOptions`` from parsed CLI arguments."""

    def f(k: str, d: bool = False) -> bool:
        return bool(getattr(args, k, d))

    sd, ap = f("shutdown_all"), f("apply")
    age = str(getattr(args, "session_age", "7d") or "7d")
    ig = str(getattr(args, "idle_grace", "") or clean.DEFAULT_IDLE_GRACE)
    ng = str(getattr(args, "nudge_grace", "") or clean.DEFAULT_NUDGE_GRACE)
    return clean.CleanOptions(
        age,
        f("include_done", True),
        f("include_idle"),
        ig,
        ng,
        f("dry_run") or (sd and not ap),
        f("force"),
        ap,
        f("host_sessions"),
        sd,
    )


def _maybe_restart_oversee(
    opts: clean.CleanOptions, rc: int, restart: Callable[[], int] | None
) -> int:
    """Start a fresh ``oversee`` session after ``--shutdown-all --apply``."""
    if not (opts.shutdown_all and not opts.dry_run and restart is not None):
        return rc
    if (r_rc := restart()) != 0:
        _ = sys.stderr.write(f"agent-ops clean: oversee restart failed ({r_rc})\n")
        return 1
    _ = sys.stdout.write(
        "clean: restarted fresh oversee waiting on owner instructions\n"
    )
    return rc


def cmd_clean_args(
    args: argparse.Namespace, *, restart_oversee: Callable[[], int] | None = None
) -> int:
    """CLI entry point for ``agent-ops clean``."""
    if (denied := divisions.require_orchestrator(os.environ)) is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    opts = _build_clean_opts(args)
    try:
        res = clean.run_clean(opts)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    rc = _report_clean(opts, res)
    return _maybe_restart_oversee(opts, rc, restart_oversee)
