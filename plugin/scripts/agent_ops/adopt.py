"""Adopt runs the owner already started by other means.

A hook calls ``detect_markers`` when a session has no run. If a marker shows a
long run is under way, the session is adopted as a declared run that takes its
deadline from the marker instead of being blocked.

A marker whose deadline has passed is never adopted, and neither is one whose
earlier adopted run has ended (``runs.marker_spent``), so an ended run is not
reborn on the session's next call. A coordinator marker is per session
(``coord:<status file>:<session id>``) and its deadline is the status file's
modification time plus 12 h, so a status file older than 12 h adopts nobody.
Loop tool calls are not markers that can be spent: each wake renews the loop's
run.
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime
from pathlib import Path

from agent_ops.declare import Run, make_run
from agent_ops.runs import marker_spent

DEFAULT_HOURS = 12.0
HOUR = 3600.0
BUSY_TIMEOUT_SECONDS = 0.05
LOOP_TOOLS = frozenset({"ScheduleWakeup", "Monitor", "CronCreate"})

_DEADLINE = re.compile(
    r"^Start and deadline:.* to (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) \S+ \(([^)]+)\)\.?\s*$",
    re.MULTILINE,
)
_GITDIR = re.compile(r"^gitdir:\s*(.+?)\s*$", re.MULTILINE)


def _adopted(
    goal: str, deadline: float, now: float, source: str, marker: str = ""
) -> Run:
    hours = max(0.0, (deadline - now) / HOUR)
    run = make_run(goal=goal, hours=hours, deadline=deadline, now=now, source=source)
    run.marker = marker
    return run


def _usable(marker: str, deadline: float, now: float) -> bool:
    """A marker may be adopted while its deadline is ahead and it is not spent."""
    return deadline > now and not marker_spent(marker)


def _repo_root(cwd: Path) -> Path | None:
    for folder in (cwd, *cwd.parents):
        if (folder / ".git").exists():
            return folder
    return None


def _main_checkout(root: Path) -> Path | None:
    """The main checkout of a worktree, read from its ``.git`` file.

    The file says ``gitdir: <main>/.git/worktrees/<name>``. No git subprocess.
    """
    marker = root / ".git"
    if not marker.is_file():
        return None
    try:
        match = _GITDIR.search(marker.read_text())
    except OSError:
        return None
    if match is None:
        return None
    gitdir = Path(match.group(1))
    if not gitdir.is_absolute():
        gitdir = root / gitdir
    if gitdir.parent.name != "worktrees":
        return None
    return gitdir.parent.parent.parent


def _roots(cwd: str) -> list[Path]:
    """The repo root for the cwd, then its main checkout when it is a worktree."""
    root = _repo_root(Path(cwd))
    if root is None:
        return []
    main = _main_checkout(root)
    return [root] if main is None else [root, main]


def _contract_deadline(path: Path) -> float | None:
    try:
        match = _DEADLINE.search(path.read_text())
    except OSError:
        return None
    if match is None:
        return None
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        zone = ZoneInfo(match.group(2))
        moment = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M").replace(
            tzinfo=zone
        )
    except (ZoneInfoNotFoundError, ValueError):
        return None
    return moment.timestamp()


def _overnight(roots: list[Path], now: float) -> Run | None:
    best: tuple[float, Path] | None = None
    for root in roots:
        for contract in sorted(root.glob(".superpowers/overnight/*/contract.md")):
            deadline = _contract_deadline(contract)
            if deadline is None or not _usable(f"overnight:{contract}", deadline, now):
                continue
            if best is None or deadline > best[0]:
                best = (deadline, contract)
    if best is None:
        return None
    deadline, contract = best
    goal = f"overnight run {contract.parent.name}"
    return _adopted(goal, deadline, now, "overnight", f"overnight:{contract}")


def _codex_goal(session_id: str, now: float) -> Run | None:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    db = home / "goals_1.sqlite"
    if not db.is_file():
        return None
    query = (
        "select created_at_ms from thread_goals where thread_id=? and status='active'"
    )
    import sqlite3
    from contextlib import closing

    try:
        with closing(
            sqlite3.connect(
                f"{db.as_uri()}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_SECONDS
            )
        ) as con:
            rows: list[tuple[object, ...]] = con.execute(
                query, (session_id,)
            ).fetchall()
    except sqlite3.Error:
        return None
    started = [
        round(row[0])
        for row in rows
        if isinstance(row[0], (int, float)) and not isinstance(row[0], bool)
    ]
    if not started:
        return None
    latest = max(started)
    deadline = latest / 1000 + DEFAULT_HOURS * HOUR
    marker = f"codex:{session_id}:{latest}"
    if not _usable(marker, deadline, now):
        return None
    return _adopted("Codex goal", deadline, now, "codex-goal", marker)


def _coordinator_folders(roots: list[Path], cwd: str) -> list[Path]:
    start = Path(cwd)
    folders = [start, *start.parents]
    home = Path.home()
    if home in folders:
        folders = folders[: folders.index(home) + 1]
    if roots:
        folders = [
            f for f in (start, *start.parents) if f == roots[0] or roots[0] in f.parents
        ]
        folders.extend(roots[1:])
    return folders


def _modified(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def coordinator_deadline(run: Run) -> float | None:
    """The renewed deadline of a coordinator run: its status file's
    modification time plus 12 h, or None when the file cannot be read.

    The marker is ``coord:<status file>:<session id>``. A session id never
    holds a colon, so the last one splits it off.
    """
    path, _, _ = run.marker.removeprefix("coord:").rpartition(":")
    if not run.marker.startswith("coord:") or not path:
        return None
    if not Path(path).name.endswith("-status.json"):
        return None
    modified = _modified(Path(path))
    return None if modified is None else modified + DEFAULT_HOURS * HOUR


def _coordinator(
    roots: list[Path], cwd: str, session_id: str, now: float
) -> Run | None:
    for folder in _coordinator_folders(roots, cwd):
        for status in sorted(folder.glob(".coord/*-status.json")):
            modified = _modified(status)
            if modified is None or now - modified >= DEFAULT_HOURS * HOUR:
                continue
            deadline = modified + DEFAULT_HOURS * HOUR
            marker = f"coord:{status}:{session_id}"
            if _usable(marker, deadline, now):
                return _adopted(
                    "coordinator worker", deadline, now, "coordinator", marker
                )
    return None


def detect_markers(
    cwd: str,
    session_id: str,
    host: str,
    tool_name: str | None,
    *,
    now: float | None = None,
) -> Run | None:
    """Return an adopted run when a marker shows a long run, else None.

    Checked in order: an overnight contract (its own deadline), an active
    Codex goal (12 h after it started), a loop tool call, and a coordinator
    status file. A status file adopts a session while it was modified less
    than 12 h ago, and the run's deadline is its modification time plus 12 h.
    The marker is per session, ``coord:<status file>:<session id>``, so one
    session's ended run never blocks another session on the same file. The
    run's ``marker`` names the marker it came from; the caller passes it to
    ``runs.remember_marker`` once the run is saved. A loop tool call gives
    12 h from ``now``. Each wake calls this again, and the caller renews the
    run's deadline from the new run, which is how the 12 h renews.
    """
    moment = time.time() if now is None else now
    roots = _roots(cwd)
    found = _overnight(roots, moment)
    if found is None and host == "codex":
        found = _codex_goal(session_id, moment)
    if found is None and tool_name in LOOP_TOOLS:
        found = _adopted(
            f"{tool_name} loop", moment + DEFAULT_HOURS * HOUR, moment, "loop"
        )
    if found is None:
        found = _coordinator(roots, cwd, session_id, moment)
    return found
