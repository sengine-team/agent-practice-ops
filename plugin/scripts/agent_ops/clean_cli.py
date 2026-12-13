"""CLI argument parser and entry point for ``agent-ops clean``."""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import clean, cleanup, divisions
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

    from agent_ops import clean_idle
    from agent_ops.commands import CommandResult, Runner
    from agent_ops.jsontypes import JsonObject


def configure_clean_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops clean`` flags on ``cmd``."""
    cmd.description = (
        "Clean worker panes and prune stale session records. Live interactive tabs "
        "stay open. Unfocused exited or stopped interactive tabs can be closed."
    )
    _ = cmd.add_argument("--session-age", default="7d", help="prune old session files")
    _ = cmd.add_argument(
        "--include-done",
        dest="include_done",
        action="store_true",
        default=True,
        help="close unfocused done and stale idle worker panes (default)",
    )
    _ = cmd.add_argument(
        "--keep-done",
        dest="include_done",
        action="store_false",
        help="keep done and idle worker panes open",
    )
    _ = cmd.add_argument(
        "--include-idle",
        action="store_true",
        help="close all unfocused idle worker panes",
    )
    _ = cmd.add_argument(
        "--idle-grace",
        default=clean.DEFAULT_IDLE_GRACE,
        help="grace period before closing unfocused idle worker panes (default 10m)",
    )
    _ = cmd.add_argument(
        "--nudge-grace",
        default=clean.DEFAULT_NUDGE_GRACE,
        help="idle time with uncommitted dispatch edits before queuing a worker reminder "
        "once (default 30m)",
    )
    _ = cmd.add_argument("--dry-run", action="store_true", help="preview without edits")
    cleanup.configure_flags(cmd)
    _ = cmd.add_argument(
        "--force",
        action="store_true",
        help="close done/idle worker panes without a completion receipt or clean worktree",
    )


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
    for line in res.closure_lines:
        _ = sys.stdout.write(f"clean: {line}\n")
    skipped = res.held_lines or tuple(f"skipped {pane}" for pane in res.held_panes)
    for line in skipped:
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
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    grace = str(
        getattr(args, "idle_grace", clean.DEFAULT_IDLE_GRACE)
        or clean.DEFAULT_IDLE_GRACE
    )
    nudge = str(
        getattr(args, "nudge_grace", clean.DEFAULT_NUDGE_GRACE)
        or clean.DEFAULT_NUDGE_GRACE
    )
    opts = clean.CleanOptions(
        session_age=str(getattr(args, "session_age", "7d") or "7d"),
        include_done=bool(getattr(args, "include_done", True)),
        include_idle=bool(getattr(args, "include_idle", False)),
        idle_grace=grace,
        nudge_grace=nudge,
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


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _host_pair(item: object) -> tuple[str, str] | None:
    if not _is_table(item) or item.get("enabled", True) is False:
        return None
    mach = item.get("herdr_machine")
    if not isinstance(mach, str) or not mach.strip():
        return None
    name = item.get("name")
    return (name.strip() if isinstance(name, str) else "", mach.strip())


def enabled_offload_machines() -> tuple[tuple[str, str], ...]:
    """Return enabled ``(host_name, herdr_machine)`` pairs from ``host.toml``."""
    raw_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(raw_cfg) if raw_cfg else Path.home() / ".config"
    try:
        parsed: dict[str, object] = tomllib.loads(
            (base / "agent-practice" / "host.toml").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return ()
    raw = parsed.get("offload")
    if not is_list(raw):
        return ()
    return tuple(pair for item in raw if (pair := _host_pair(item)) is not None)


def bind_remote(herdr: Runner, machine: str) -> Runner:
    """Return a Herdr runner bound to ``--machine <machine>``."""

    def run(args: Sequence[str]) -> CommandResult:
        return herdr(["--machine", machine, *args])

    return run


def pane_key(machine: str, pane_id: str) -> str:
    """Namespace remote pane IDs as ``<herdr_machine>/<pane_id>``."""
    return f"{machine}/{pane_id}" if machine else pane_id


def idle_reason(
    ctx: clean_idle.IdleContext,
    row: JsonObject,
    agent: JsonObject | None,
    entry: clean_idle.IdleEntry,
    cutoff: float,
) -> str:
    """Close reason for an idle pane (remote panes skip local filesystem checks)."""
    from agent_ops import clean_idle

    if not ctx.remote:
        return clean_idle.idle_close_reason(ctx, row, agent, entry, cutoff)
    if entry.since <= cutoff:
        return "idle grace expired"
    did = clean_idle.dispatch_id_for_pane(ctx, row, agent)
    return "dispatch ended" if did and did in ctx.brief_runs else ""
