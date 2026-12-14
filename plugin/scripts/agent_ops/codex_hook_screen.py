"""Read exact Codex hook errors and foreground identity from Herdr."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner

_SCAN_SECONDS = 30
_WORKERS = 12
_LINES = "120"
_REASON = "└ plugin contents changed; hook approval required"

_PLACEHOLDER = "\u203a Ask Codex to do anything"
_SHORTCUTS = re.compile(r"← for agents · \? for shortcuts(?:\s+⚠ .+ · f2 to view)?")


def occurrences(screen: str) -> list[str]:
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    # A relaunched TUI can share the terminal's scrollback with its predecessor.
    start = max(
        (i for i, line in enumerate(lines) if line.startswith(">_ OpenAI Codex (")),
        default=0,
    )
    return [
        sha256("\n".join(lines[max(start, i - 5) : i]).encode()).hexdigest()
        for i in range(start + 1, len(lines))
        if lines[i] == _REASON and lines[i - 1] == "• Hook failed"
    ]


def process_info(run: Runner, pane: str) -> JsonObject:
    reply = run(["pane", "process-info", "--pane", pane])
    data = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = data.get("result") if data is not None else None
    info = result.get("process_info") if isinstance(result, JsonObject) else None
    return info if isinstance(info, JsonObject) else JsonObject()


def embedded_argv(info: JsonObject) -> list[str]:
    """Read the recorded arguments of the foreground embedded Codex process."""
    processes = info.get("foreground_processes")
    if is_list(processes):
        for proc in processes:
            if (
                isinstance(proc, JsonObject)
                and proc.get("name") == "codex"
                and is_list(argv := proc.get("argv"))
                and "--no-daemon" in argv
                and all(isinstance(arg, str) for arg in argv)
            ):
                return [arg for arg in argv if isinstance(arg, str)]
    return []


def empty_composer(screen: str) -> bool:
    """Recognize empty composers in the current and older Codex layouts."""
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    if (
        len(lines) >= 3
        and lines[-3] == _PLACEHOLDER
        and " · " in lines[-2]
        and _SHORTCUTS.fullmatch(lines[-1])
    ):
        return True
    dividers = [index for index, line in enumerate(lines) if set(line) == {"─"}]
    if len(dividers) < 2:
        return False
    composer = lines[dividers[-2] + 1 : dividers[-1]]
    return composer in (["\u203a"], [_PLACEHOLDER]) and not any(
        line.startswith("\u203a") for line in lines[dividers[-1] + 1 :]
    )


@dataclass(frozen=True)
class PaneSnapshot:
    """Visible evidence and foreground identity from a single Herdr pane."""

    errors: list[str]
    process: object
    read_ok: bool


def _snapshot(run: Runner, pane: str, structured: bool) -> PaneSnapshot:
    screen = run(
        ["pane", "read", pane, "--source", "recent-unwrapped", "--lines", _LINES]
    )
    read_ok = screen.returncode == 0
    errors = occurrences(screen.stdout) if read_ok else []
    info = process_info(run, pane) if errors or structured else JsonObject()
    return PaneSnapshot(errors, info.get("foreground_process_group_id"), read_ok)


def read_panes(
    run: Runner, panes: Mapping[str, bool], *, now: float
) -> dict[str, PaneSnapshot]:
    """Poll panes concurrently within the time available to the scheduled scan."""
    if not panes:
        return {}
    ordered = sorted(panes)
    offset = (int(now // 120) * _WORKERS) % len(ordered)
    pool = ThreadPoolExecutor(max_workers=_WORKERS)
    try:
        futures = {
            pool.submit(_snapshot, run, pane, panes[pane]): pane
            for pane in ordered[offset:] + ordered[:offset]
        }
        completed, _ = wait(futures, timeout=_SCAN_SECONDS)
        return {futures[future]: future.result() for future in completed}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
