"""CLI argument parser and entry point for ``agent-ops clean``."""

from __future__ import annotations

import os
import re
import shlex
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import clean, cleanup, divisions, offload_guard
from agent_ops.commands import make_runner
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


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


type OffloadMachine = tuple[str, str, str, str]
_REMOTE_WT = re.compile(r"/\.worktrees/|/dispatch-")
_GIT, _SSH = (
    "git --no-optional-locks",
    ("-o", "BatchMode=yes", "-o", "ConnectTimeout=5"),
)


def _host_pair(item: object) -> OffloadMachine | None:
    if not _is_table(item) or item.get("enabled", True) is False:
        return None
    keys = ("name", "herdr_machine", "ssh_host", "workspace_root")
    name, mach, ssh, root = (
        v.strip() if isinstance(v := item.get(k), str) else "" for k in keys
    )
    return (name, mach, ssh, root) if mach else None


def enabled_offload_machines() -> tuple[OffloadMachine, ...]:
    """Return enabled ``(name, herdr_machine, ssh_host, workspace_root)`` hosts."""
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


def remote_dirty(ssh_host: str, root: str, cwds: Sequence[str]) -> bool:
    """True when a remote worktree is dirty or ``peer-ssh`` cannot check it.

    ``peer-ssh`` rides this machine's existing master, so a host with no master
    exits 255 at once, never asks for a security-key touch, and counts as dirty.
    """
    base = f"{root.rstrip('/') or chr(0)}/"
    run = make_runner(offload_guard.PEER_SSH, seconds=15.0)
    for wt in (c for c in cwds if _REMOTE_WT.search(c) or c.startswith(base)):
        q = shlex.quote(wt)
        cmd = f"if [ -d {q} ]; then {_GIT} -C {q} status --porcelain -unormal; fi"
        done = run((*_SSH, ssh_host, cmd)) if ssh_host else None
        if done is None or done.returncode != 0 or done.stdout.strip():
            return True
    return False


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
