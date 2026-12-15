"""CLI argument parser and entry point for ``agent-ops clean``."""

from __future__ import annotations

import os
import re
import shlex
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard, final

from agent_ops import clean, clean_wait, cleanup, divisions
from agent_ops.commands import (
    COMMAND_TIMEOUT,
    PEER_SSH,
    TIMED_OUT,
    CommandResult,
    make_runner,
)
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence

    from agent_ops import clean_idle
    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject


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
    _ = add(
        "--shutdown-all", action="store_true", help="close all panes, restart oversee"
    )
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


def cmd_clean_args(
    args: argparse.Namespace, *, restart_oversee: Callable[[], int] | None = None
) -> int:
    """CLI entry point for ``agent-ops clean``."""
    if (denied := divisions.require_orchestrator(os.environ)) is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    opts = clean_wait.build_clean_opts(
        args, clean.DEFAULT_IDLE_GRACE, clean.DEFAULT_NUDGE_GRACE
    )
    try:
        res = clean.run_clean(opts)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    rc = _report_clean(opts, res)
    return clean_wait.maybe_restart_oversee(opts, rc, restart_oversee)


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


type OffloadMachine = tuple[str, str, str, str]
_REMOTE_WT = re.compile(r"/\.worktrees/|/dispatch-")
_GIT = "git --no-optional-locks"
_SSH = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=5")


def _host_pair(item: object) -> OffloadMachine | None:
    if not _is_table(item) or item.get("enabled", True) is False:
        return None
    vals = [
        v.strip() if isinstance(v := item.get(k), str) else ""
        for k in ("name", "herdr_machine", "ssh_host", "workspace_root")
    ]
    return (vals[0], vals[1], vals[2], vals[3]) if vals[1] else None


def enabled_offload_machines() -> tuple[OffloadMachine, ...]:
    """Return enabled ``(name, herdr_machine, ssh_host, workspace_root)`` hosts."""
    base = (
        Path(raw)
        if (raw := os.environ.get("XDG_CONFIG_HOME", "").strip())
        else Path.home() / ".config"
    )
    try:
        parsed = tomllib.loads(
            (base / "agent-practice" / "host.toml").read_text("utf-8")
        )
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return ()
    if not (raw_list := parsed.get("offload")) or not is_list(raw_list):
        return ()
    return tuple(p for x in raw_list if (p := _host_pair(x)))


def remote_dirty(
    ssh_host: str,
    root: str,
    cwds: Sequence[str],
    *,
    timed_out: set[str] | None = None,
) -> bool:
    """True when a remote worktree is dirty or ``peer-ssh`` cannot check it."""
    base = f"{root.rstrip('/') or chr(0)}/"
    wts = [c for c in cwds if _REMOTE_WT.search(c) or c.startswith(base)]
    if not wts:
        return False
    if not ssh_host or (timed_out is not None and ssh_host in timed_out):
        return True
    parts = [
        f"if [ -d {(q := shlex.quote(w))} ]; then {_GIT} -C {q} status --porcelain -unormal || exit 1; fi"
        for w in wts
    ]
    done = make_runner(PEER_SSH, seconds=8.0)((*_SSH, ssh_host, "; ".join(parts)))
    if done.returncode == TIMED_OUT and timed_out is not None:
        timed_out.add(ssh_host)
    return done.returncode != 0 or bool(done.stdout.strip())


@final
class RemoteRunner:
    """Bounded ``herdr --machine`` runner that latches on first timeout."""

    def __init__(self, herdr: Runner, machine: str) -> None:
        self._herdr = herdr
        self._machine = machine
        self.timed_out = False

    def __call__(self, args: Sequence[str]) -> CommandResult:
        if self.timed_out:
            return CommandResult(TIMED_OUT, "", f"{self._machine}: timed out")
        tok = COMMAND_TIMEOUT.set(min(8.0, COMMAND_TIMEOUT.get()))
        try:
            res = self._herdr(["--machine", self._machine, *args])
        finally:
            COMMAND_TIMEOUT.reset(tok)
        if res.returncode == TIMED_OUT:
            self.timed_out = True
        return res


def bind_remote(herdr: Runner, machine: str) -> RemoteRunner:
    """Return a bounded Herdr runner for ``--machine <machine>`` that fails fast."""
    return RemoteRunner(herdr, machine)


def run_parallel[T, R](fn: Callable[[T], R], items: Sequence[T]) -> list[R]:
    """Run ``fn`` across ``items`` in a small thread pool preserving contextvars."""
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=min(4, len(items))) as pool:
        futs = [pool.submit(copy_context().run, fn, item) for item in items]
        return [f.result() for f in futs]


def pane_key(machine: str, pane_id: str) -> str:
    """Namespace remote pane IDs as ``<herdr_machine>/<pane_id>``."""
    return f"{machine}/{pane_id}" if machine else pane_id


def idle_reason(
    ctx: clean_idle.IdleContext,
    row: JsonObject,
    ag: JsonObject | None,
    entry: clean_idle.IdleEntry,
    cutoff: float,
) -> str:
    """Close reason for an idle pane (remote panes skip local filesystem checks)."""
    from agent_ops import clean_idle

    if not ctx.remote:
        return clean_idle.idle_close_reason(ctx, row, ag, entry, cutoff)
    if entry.since <= cutoff:
        return "idle grace expired"
    did = clean_idle.dispatch_id_for_pane(ctx, row, ag)
    return "dispatch ended" if did and did in ctx.brief_runs else ""
