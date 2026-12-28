"""Find worker panes whose top-level agent exited, and the processes it left behind."""

from __future__ import annotations

import json
import os
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.commands import Runner

STALE_AGENT_SECONDS = 300.0
AGENT_NAMES = frozenset({"agy", "claude", "codex", "grok"})
_TRACKER_FILE = "clean-agent-gone.json"
_FORGET_AFTER = 7 * 86400.0

type Proc = tuple[int, int, str]
type SessionProcs = Callable[[int], list[Proc]]
type Killer = Callable[[int, int], None]


@dataclass(frozen=True)
class PaneProcs:
    """Whether a pane's agent has exited, and the process groups left in its session."""

    agent_gone: bool
    orphan_groups: tuple[int, ...] = ()


def _proc_session(stat: str) -> tuple[int, int, str] | None:
    """Parse pgrp, session and comm from ``/proc/<pid>/stat``."""
    head, sep, tail = stat.rpartition(")")
    if not sep:
        return None
    fields = tail.split()
    comm = head.partition("(")[2]
    try:
        return int(fields[2]), int(fields[3]), comm
    except (IndexError, ValueError):
        return None


def proc_session_procs(sid: int) -> list[Proc]:
    """Every live process in session ``sid`` as ``(pid, pgid, comm)``."""
    found: list[Proc] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            parsed = _proc_session((entry / "stat").read_text(encoding="utf-8"))
        except OSError:
            continue
        if parsed is not None and parsed[1] == sid:
            found.append((int(entry.name), parsed[0], parsed[2]))
    return found


def _info(herdr: Runner, pane_id: str) -> JsonObject | None:
    res = herdr(["pane", "process-info", "--pane", pane_id])
    parsed = loads_object(res.stdout if res.returncode == 0 else "")
    result = parsed.get("result") if parsed is not None else None
    info = result.get("process_info") if isinstance(result, JsonObject) else None
    return info if isinstance(info, JsonObject) else None


def _names(info: JsonObject) -> set[str]:
    procs = info.get("foreground_processes")
    rows = procs if is_list(procs) else []
    return {str(p.get("name", "")).lower() for p in rows if isinstance(p, JsonObject)}


def inspect(
    herdr: Runner, pane_id: str, session_procs: SessionProcs = proc_session_procs
) -> PaneProcs:
    """The shell holds the foreground and no agent runs in the pane's session."""
    info = _info(herdr, pane_id)
    shell = info.get("shell_pid") if info is not None else None
    if info is None or not isinstance(shell, int) or isinstance(shell, bool):
        return PaneProcs(agent_gone=False)
    if info.get("foreground_process_group_id") != shell or _names(info) & AGENT_NAMES:
        return PaneProcs(agent_gone=False)
    rest = [p for p in session_procs(shell) if p[0] != shell]
    if any(comm.lower() in AGENT_NAMES for _, _, comm in rest):
        return PaneProcs(agent_gone=False)
    groups = sorted({pgid for _, pgid, _ in rest if pgid not in (0, shell)})
    return PaneProcs(agent_gone=True, orphan_groups=tuple(groups))


def terminate_groups(groups: tuple[int, ...], kill: Killer = os.killpg) -> list[str]:
    """Send SIGTERM to each orphaned process group; return any failures."""
    errors: list[str] = []
    for pgid in groups:
        try:
            kill(pgid, signal.SIGTERM)
        except ProcessLookupError:
            continue
        except OSError as exc:
            errors.append(f"process group {pgid}: {exc}")
    return errors


def load_tracker(state_dir: Path) -> dict[str, float]:
    """First time each pane was seen with its agent gone."""
    raw = loads_object(_read(state_dir / _TRACKER_FILE))
    if raw is None:
        return {}
    return {
        k: float(v)
        for k, v in raw.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def save_tracker(state_dir: Path, seen: Mapping[str, float], now: float) -> None:
    """Persist the tracker, forgetting panes not seen for a week."""
    keep = {k: v for k, v in seen.items() if now - v < _FORGET_AFTER}
    path = state_dir / _TRACKER_FILE
    tmp = path.with_suffix(".tmp")
    state_dir.mkdir(parents=True, exist_ok=True)
    _ = tmp.write_text(json.dumps(keep, sort_keys=True), encoding="utf-8")
    _ = tmp.replace(path)
