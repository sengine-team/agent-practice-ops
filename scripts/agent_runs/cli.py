"""The ``agent-runs`` command: declare, inspect, resume and end runs.

``start`` declares a run from the short form, such as ``8h fix the cache`` or
``till 6am finish phase 4``. It cannot bind the session that runs it through
the environment, because a running session's environment is fixed. The hook
binds that session instead when its own shell call printed the new run id,
and a pending note lets one brand-new session in the same folder join.

``resume`` and ``end`` are for the owner. Exit codes: 0 done, 1 no such run
or the change is not allowed, 2 bad arguments.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_runs import paths
from agent_runs.decide import owner_prompt
from agent_runs.declare import describe, parse_short
from agent_runs.runs import (
    ENV_RUN_ID,
    all_runs,
    bind_pending,
    create_run,
    load_run,
    load_session,
    locked_run,
    locked_session,
    log_event,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_runs.declare import Run

PENDING_LINE = "Bound when this session's next tool call runs."
LIVE = frozenset({"running", "paused", "wrapping-up", "draining"})
RESUMABLE = frozenset({"paused", "draining"})
_SINCE = re.compile(r"(\d+(?:\.\d+)?)([smhd])", re.IGNORECASE)
_UNIT_SECONDS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


class _Args(argparse.Namespace):
    """Typed results; each subcommand sets only the fields it defines."""

    command: str
    words: list[str]
    id: str | None
    since: str | None


class _JsonObject(dict[str, object]):
    """What ``json.loads`` builds for each object, so a type check narrows it."""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-runs", description="Declare and manage unattended agent runs."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="declare a run, such as: start 8h fix it")
    _ = start.add_argument("words", nargs="+", help="length, then the goal")
    status = sub.add_parser("status", help="show one run, or every live run")
    _ = status.add_argument("id", nargs="?")
    resume = sub.add_parser("resume", help="resume a paused run or session")
    _ = resume.add_argument("id")
    end = sub.add_parser("end", help="end a run")
    _ = end.add_argument("id")
    _ = sub.add_parser("list", help="list every run, newest first")
    events = sub.add_parser("events", help="print logged events")
    _ = events.add_argument("--since", help="a length such as 2h, or an ISO time")
    return parser


def _out(line: str) -> None:
    _ = sys.stdout.write(f"{line}\n")


def _err(line: str) -> None:
    _ = sys.stderr.write(f"agent-runs: {line}\n")


def _clock(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ commands


def _start(words: Sequence[str], now: float, cwd: str) -> int:
    try:
        run = parse_short(" ".join(words), now)
    except ValueError as exc:
        _err(str(exc))
        return 2
    create_run(run)
    bind_pending(run, cwd, secrets.token_hex(8), now=now)
    log_event("declare", run=run.id, goal=run.goal, deadline=run.deadline, cwd=cwd)
    _out(describe(run))
    _out(PENDING_LINE)
    _out(f"Optional, to bind a new session instead: export {ENV_RUN_ID}={run.id}")
    return 0


def _show(run: Run) -> None:
    _out(describe(run))
    reasons: list[str] = []
    for session_id in run.sessions:
        session = load_session(session_id)
        if session is not None and session.paused_reason:
            reasons.append(session.paused_reason)
    status = run.status
    if reasons:
        status = f"{status} ({'; '.join(dict.fromkeys(reasons))})"
    _out(f"Status: {status}")
    _out(
        f"Source: {run.source}. Sessions: {len(run.sessions)}. "
        f"Agents: {run.agents} of {run.max_agents}."
    )
    _out(f"Report: {run.report}")


def _status(run_id: str | None) -> int:
    if run_id is not None:
        run = load_run(run_id)
        if run is None:
            _err(f"No run {run_id}.")
            return 1
        _show(run)
        return 0
    live = [run for run in all_runs() if run.status in LIVE]
    if not live:
        _out("No running or paused runs.")
    for index, run in enumerate(live):
        if index:
            _out("")
        _show(run)
    return 0


def _resume_sessions(session_ids: Sequence[str], run_id: str, now: float) -> None:
    """Clear each session's pause. Run lock released first: session, then run."""
    for session_id in session_ids:
        if load_session(session_id) is None:
            continue  # never create state for a session that has none
        with locked_session(session_id) as session:
            if session.run_id == run_id:
                owner_prompt(session, None, now)


def _resume_run(run_id: str, now: float) -> int:
    with locked_run(run_id) as run:
        if run is None:
            _err(f"Run {run_id} has no readable record.")
            return 1
        status = run.status
        if status in RESUMABLE:
            run.status = "running"
        sessions = list(run.sessions)
    if status == "running":
        _out(f"Run {run_id} is already running.")
        return 0
    if status not in RESUMABLE:
        _err(f"Run {run_id} is {status}; start a new run instead.")
        return 1
    _resume_sessions(sessions, run_id, now)
    log_event("resume", run=run_id, by="owner", previous=status)
    _out(f"Run {run_id} resumed.")
    return 0


def _resume(ident: str, now: float) -> int:
    """Resume a run by its id, or by the id of a session in it.

    A session bound to a paused run resumes the whole run, so the run is
    never left paused behind a session that says it resumed.
    """
    if load_run(ident) is not None:
        return _resume_run(ident, now)
    session = load_session(ident)
    if session is None:
        _err(f"No run or session {ident}.")
        return 1
    run = load_run(session.run_id) if session.run_id is not None else None
    if run is not None and run.status in RESUMABLE:
        return _resume_run(run.id, now)
    if run is not None and run.status == "ended":
        _err(
            f"Run {run.id} has ended. Session {ident} stays detached until the "
            "owner's next prompt or a new agent-runs start."
        )
        return 1
    with locked_session(ident) as state:
        owner_prompt(state, None, now)
    log_event("resume", run=session.run_id, session=ident, by="owner")
    if run is not None:
        _out(f"Session {ident} is in run {run.id}, which is {run.status}.")
    else:
        _out(f"Session {ident} resumed.")
    return 0


def _end(run_id: str) -> int:
    if load_run(run_id) is None:
        _err(f"No run {run_id}.")
        return 1
    with locked_run(run_id) as run:
        if run is None:
            _err(f"Run {run_id} has no readable record.")
            return 1
        previous = run.status
        run.status = "ended"
    if previous == "ended":
        _out(f"Run {run_id} had already ended.")
        return 0
    log_event("end", run=run_id, by="owner", previous=previous)
    _out(f"Run {run_id} ended.")
    _out("Its sessions leave the run on the owner's next prompt.")
    return 0


def _list() -> int:
    runs = all_runs()
    if not runs:
        _out("No runs.")
    for run in runs:
        _out(f"{run.id}  {run.source:<9} {run.status:<11} {_clock(run.deadline)}")
    return 0


def _cutoff(since: str, now: float) -> float | None:
    match = _SINCE.fullmatch(since.strip())
    if match is not None:
        return now - float(match.group(1)) * _UNIT_SECONDS[match.group(2).lower()]
    try:
        return datetime.fromisoformat(since.strip()).timestamp()
    except ValueError:
        return None


def _stamp(line: str) -> float | None:
    try:
        raw: object = json.loads(line, object_pairs_hook=_JsonObject)
    except ValueError:
        return None
    if not isinstance(raw, _JsonObject):
        return None
    value = raw.get("ts")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _events(since: str | None, now: float) -> int:
    cutoff = None
    if since is not None:
        cutoff = _cutoff(since, now)
        if cutoff is None:
            _err(f"--since needs a length like 2h or an ISO time, not {since!r}")
            return 2
    try:
        lines = paths.events_file().read_text().splitlines()
    except FileNotFoundError:
        return 0
    skipped = 0
    for line in lines:
        stamp = _stamp(line)
        if stamp is None:
            skipped += 1
        elif cutoff is None or stamp >= cutoff:
            _out(line)
    if skipped:
        _err(f"skipped {skipped} unreadable line(s) in {paths.events_file()}")
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    now: float | None = None,
    cwd: str | None = None,
) -> int:
    """Run one ``agent-runs`` command and return its exit code."""
    args = _parser().parse_args(argv, namespace=_Args())
    moment = time.time() if now is None else now
    if args.command == "start":
        return _start(args.words, moment, cwd if cwd is not None else str(Path.cwd()))
    if args.command == "status":
        return _status(args.id)
    if args.command == "resume":
        return _resume(args.id or "", moment)
    if args.command == "end":
        return _end(args.id or "")
    if args.command == "list":
        return _list()
    return _events(args.since, moment)
