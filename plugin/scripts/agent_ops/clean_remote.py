"""Discover remote workers and bound their Herdr and Git probes."""

from __future__ import annotations

import os
import re
import shlex
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard, final

from agent_ops import clean_sessions, dirty_report, interactive_store
from agent_ops.commands import (
    COMMAND_TIMEOUT,
    PEER_SSH,
    TIMED_OUT,
    CommandResult,
    make_runner,
)
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject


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
    raw = os.environ.get("XDG_CONFIG_HOME", "").strip()
    cfg = (Path(raw) if raw else Path.home() / ".config") / "agent-practice/host.toml"
    try:
        parsed = tomllib.loads(cfg.read_text("utf-8"))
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
    return done.returncode != 0 or bool(dirty_report.no_pycache(done.stdout).strip())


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


def run_parallel[T, R](fn: Callable[[T], R], items: Sequence[T]) -> list[R]:
    """Run ``fn`` across ``items`` in a small thread pool preserving contextvars."""
    with ThreadPoolExecutor(max_workers=max(1, min(4, len(items)))) as pool:
        futs = [pool.submit(copy_context().run, fn, item) for item in items]
        return [f.result() for f in futs]


def fetch_machine(
    herdr: Runner, shutdown_all: bool, machine: str
) -> (
    tuple[tuple[dict[str, str], dict[str, str]], list[JsonObject], list[JsonObject]]
    | bool
):
    """Fetch Herdr rows for one machine; False on error, True if empty remote."""
    workspaces = clean_sessions.classify_workspaces(herdr)
    if workspaces is None:
        return False
    if machine and not workspaces[0] and not (shutdown_all and workspaces[1]):
        return True
    pane_rows = interactive_store.herdr_rows(herdr, ["pane", "list"], "panes")
    if pane_rows is None:
        return False
    agent_rows = interactive_store.herdr_rows(herdr, ["agent", "list"], "agents")
    return False if agent_rows is None else (workspaces, pane_rows, agent_rows)
