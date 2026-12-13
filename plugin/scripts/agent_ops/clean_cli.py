"""CLI argument parser and entry point for ``agent-ops clean``."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

from agent_ops import clean, cleanup, divisions

if TYPE_CHECKING:
    import argparse


def configure_clean_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops clean`` flags on ``cmd``."""
    cmd.description = (
        "Clean worker panes and prune stale session records. Live interactive tabs "
        "stay open. Unfocused exited or stopped interactive tabs can be closed."
    )
    add = cmd.add_argument
    _ = add("--session-age", default="7d", help="prune old session files")
    _ = add("--include-done", dest="include_done", action="store_true", default=True)
    _ = add("--keep-done", dest="include_done", action="store_false")
    _ = add("--include-idle", action="store_true", help="close idle worker panes")
    _ = add("--idle-grace", default=clean.DEFAULT_IDLE_GRACE, help="idle grace (10m)")
    _ = add("--nudge-grace", default=clean.DEFAULT_NUDGE_GRACE, help="nudge grace")
    _ = add("--dry-run", action="store_true", help="preview without edits")
    cleanup.configure_flags(cmd)
    _ = add("--force", action="store_true", help="skip receipt holds")


def _report_clean(opts: clean.CleanOptions, res: clean.CleanResult) -> int:
    verb = "would close" if opts.dry_run else "closed"
    p_verb = "would prune" if opts.dry_run else "pruned"
    t_verb = "would remove" if opts.dry_run else "removed"
    _ = sys.stdout.write(
        f"clean: {verb} {len(res.closed_panes)} pane(s), "
        f"skipped {len(res.held_panes)} pane(s), "
        f"{p_verb} {len(res.pruned_sessions)} session file(s), "
        f"{t_verb} {len(res.removed_tmpdirs)} tmpdir(s)\n"
    )
    skipped = res.held_lines or tuple(f"skipped {pane}" for pane in res.held_panes)
    for line in (*res.closure_lines, *res.dirty_lines, *skipped):
        _ = sys.stdout.write(f"clean: {line}\n")
    for pane in res.nudged_panes:
        _ = sys.stdout.write(f"  queued a reminder to commit or file a brief: {pane}\n")
    if res.cleanup is not None:
        _ = sys.stdout.write(f"clean: {res.cleanup.summary_line()}\n")
    for err in res.skipped_errors:
        _ = sys.stderr.write(f"agent-ops clean: failed: {err}\n")
    return 1 if res.skipped_errors else 0


def cmd_clean_args(args: argparse.Namespace) -> int:
    """CLI entry point for ``agent-ops clean``."""
    if (denied := divisions.require_orchestrator(os.environ)) is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    opts = clean.CleanOptions(
        session_age=str(getattr(args, "session_age", "7d") or "7d"),
        include_done=bool(getattr(args, "include_done", True)),
        include_idle=bool(getattr(args, "include_idle", False)),
        idle_grace=str(getattr(args, "idle_grace", "") or clean.DEFAULT_IDLE_GRACE),
        nudge_grace=str(getattr(args, "nudge_grace", "") or clean.DEFAULT_NUDGE_GRACE),
        dry_run=bool(getattr(args, "dry_run", False)),
        force=bool(getattr(args, "force", False)),
        apply=bool(getattr(args, "apply", False)),
        host_sessions=bool(getattr(args, "host_sessions", False)),
    )
    try:
        res = clean.run_clean(opts)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    return _report_clean(opts, res)
