"""CLI argument parser and entry point for ``agent-ops clean``."""

from __future__ import annotations

import os
import re
import shlex
import sys
import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import cleanup, divisions, interactive_store
from agent_ops.commands import CommandResult, make_runner
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops import clean

_DEFAULT_IDLE_GRACE = "10m"
_DEFAULT_NUDGE_GRACE = "30m"
_REMOTE_DID_RE = re.compile(r"/dispatch-([^/\n]+)")


@dataclass(frozen=True)
class OffloadTarget:
    """Enabled remote offload host(s) sharing one ``herdr_machine``."""

    names: tuple[str, ...]
    herdr_machine: str
    ssh_host: str = ""
    workspace_roots: tuple[str, ...] = ()


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _merge_target(prev: OffloadTarget, row: JsonObject, n: str) -> OffloadTarget:
    sf = interactive_store.str_field
    ssh, ws = sf(row, "ssh_host").strip(), sf(row, "workspace_root").strip()
    names = tuple(dict.fromkeys((*prev.names, n)))
    roots = (
        tuple(dict.fromkeys((*prev.workspace_roots, ws)))
        if ws
        else prev.workspace_roots
    )
    return OffloadTarget(names, prev.herdr_machine, prev.ssh_host or ssh, roots)


def offload_targets(path: Path) -> tuple[OffloadTarget, ...]:
    """Return enabled ``[[offload]]`` hosts grouped by ``herdr_machine``."""
    try:
        parsed: dict[str, object] = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return ()
    raw, sf = parsed.get("offload"), interactive_store.str_field
    out: dict[str, OffloadTarget] = {}
    for item in raw if is_list(raw) else ():
        if not _is_table(item) or item.get("enabled") is False:
            continue
        row = JsonObject(item)
        m, n = sf(row, "herdr_machine").strip(), sf(row, "name").strip()
        if m and n:
            out[m] = _merge_target(out.get(m, OffloadTarget((), m)), row, n)
    return tuple(out.values())


def ssh_run(ssh_host: str, command: str) -> CommandResult:
    """Run one short BatchMode SSH probe on ``ssh_host``."""
    args = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=5", ssh_host, command)
    return make_runner("ssh", seconds=15.0)(args)


def _is_remote_wt(path: str, roots: Sequence[str]) -> bool:
    cleaned = path.rstrip("/")
    return (
        "/.worktrees/" in path
        or "/dispatch-" in path
        or any(
            cleaned != r and path.startswith(f"{r}/")
            for raw in roots
            if (r := raw.rstrip("/"))
        )
    )


def remote_worktree_dirty(
    ssh_host: str, cwds: Sequence[str], workspace_roots: Sequence[str]
) -> bool:
    """True when any remote worktree cwd is dirty or cannot be verified over SSH."""
    hits = [c for c in cwds if _is_remote_wt(c, workspace_roots)]
    if not hits:
        return False
    if not ssh_host:
        return True
    for wt in hits:
        q = shlex.quote(wt)
        cmd = f"if [ -d {q} ]; then git -C {q} status --porcelain --untracked-files=normal; fi"
        done = ssh_run(ssh_host, cmd)
        if done.returncode != 0 or done.stdout.strip():
            return True
    return False


def remote_cwds(pane: JsonObject, agent: JsonObject | None) -> tuple[str, ...]:
    """Return unique non-empty ``cwd`` and ``foreground_cwd`` values from pane and agent."""
    rows = (pane,) if agent is None else (pane, agent)
    vals = [
        val
        for r in rows
        for k in ("cwd", "foreground_cwd")
        if (val := interactive_store.str_field(r, k).strip())
    ]
    return tuple(dict.fromkeys(vals))


def remote_dispatch_id(pane: JsonObject, agent: JsonObject | None) -> str:
    """Extract a ``dispatch-<id>`` suffix from a remote pane or agent cwd."""
    found = _REMOTE_DID_RE.search("\n".join(remote_cwds(pane, agent)))
    return found.group(1) if found else ""


def configure_clean_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops clean`` flags on ``cmd``."""
    cmd.description = "Clean worker panes and prune stale session records."
    add = cmd.add_argument
    _ = add("--session-age", default="7d", help="prune old session files")
    _ = add("--include-done", dest="include_done", action="store_true", default=True)
    _ = add("--keep-done", dest="include_done", action="store_false")
    _ = add("--include-idle", action="store_true", help="close unfocused idle panes")
    _ = add("--idle-grace", default=_DEFAULT_IDLE_GRACE, help="idle grace (10m)")
    _ = add("--nudge-grace", default=_DEFAULT_NUDGE_GRACE, help="dirty nudge grace")
    _ = add("--dry-run", action="store_true", help="preview without edits")
    cleanup.configure_flags(cmd)
    _ = add("--force", action="store_true", help="bypass receipt and worktree holds")


def _report_clean(opts: clean.CleanOptions, res: clean.CleanResult) -> int:
    w, p, t = (
        ("would close", "would prune", "would remove")
        if opts.dry_run
        else ("closed", "pruned", "removed")
    )
    _ = sys.stdout.write(
        f"clean: {w} {len(res.closed_panes)} pane(s), skipped {len(res.held_panes)} pane(s), "
        f"{p} {len(res.pruned_sessions)} session file(s), {t} {len(res.removed_tmpdirs)} tmpdir(s)\n"
    )
    skipped = res.held_lines or tuple(f"skipped {pane}" for pane in res.held_panes)
    for line in (*res.closure_lines, *skipped):
        _ = sys.stdout.write(f"clean: {line}\n")
    for pane in res.nudged_panes:
        _ = sys.stdout.write(f"  queued a reminder to commit or file a brief: {pane}\n")
    if res.cleanup is not None:
        _ = sys.stdout.write(f"clean: {res.cleanup.summary_line()}\n")
    for err in res.skipped_errors:
        _ = sys.stderr.write(f"agent-ops clean: failed: {err}\n")
    return 1 if res.skipped_errors else 0


def _opt(ns: dict[str, object], key: str, default: str) -> str:
    return str(ns.get(key) or default)


def cmd_clean_args(args: argparse.Namespace) -> int:
    """CLI entry point for ``agent-ops clean``."""
    from agent_ops import clean

    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    ns = vars(args)
    opts = clean.CleanOptions(
        _opt(ns, "session_age", "7d"),
        bool(ns.get("include_done", True)),
        bool(ns.get("include_idle", False)),
        _opt(ns, "idle_grace", _DEFAULT_IDLE_GRACE),
        _opt(ns, "nudge_grace", _DEFAULT_NUDGE_GRACE),
        bool(ns.get("dry_run", False)),
        bool(ns.get("force", False)),
        bool(ns.get("apply", False)),
        bool(ns.get("host_sessions", False)),
    )
    try:
        res = clean.run_clean(opts)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    return _report_clean(opts, res)
