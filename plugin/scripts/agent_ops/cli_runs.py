"""Read, resume and end existing runs from the Agent Ops CLI."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import fleet, ledger, summary_format, units
from agent_ops.cli_io import err as _err
from agent_ops.cli_io import out as _out
from agent_ops.decide import owner_prompt
from agent_ops.runs import (
    all_runs,
    load_run,
    load_session,
    locked_run,
    locked_session,
    log_event,
    session_problem,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

LIVE = frozenset({"running", "paused", "wrapping-up", "draining"})
RESUMABLE = frozenset({"paused", "draining"})


def status(run_id: str | None, now: float, *, json_out: bool = False) -> int:
    found = [run for run in all_runs() if run.status in LIVE] if run_id is None else []
    if run_id is not None:
        run = load_run(run_id)
        if run is None:
            _err(f"No run {run_id}.")
            return 1
        found.append(run)
    if json_out:
        _out(summary_format.format_json(found, now, single=run_id is not None))
    elif found:
        _out("\n\n".join(fleet.format_status(run, now) for run in found))
    else:
        _out("No running or paused runs.")
    return 0


def _resume_sessions(session_ids: Sequence[str], run_id: str, now: float) -> None:
    """Clear each session's pause. Run lock released first: session, then run."""
    for session_id in session_ids:
        if load_session(session_id) is None:
            continue  # never create state for a session that has none
        with locked_session(session_id) as session:
            if session.run_id == run_id:
                owner_prompt(session, None, now)


def _note_thrash_resume(repo: str | None, run_id: str, now: float) -> None:
    """Reset the thrash window so a resumed run starts a fresh count."""
    folder = units.units_dir(Path(repo), run_id) if repo else None
    if folder is not None:
        ledger.append(folder, "thrash-resume", now, by="owner")


def _resume_run(run_id: str, now: float) -> int:
    with locked_run(run_id) as run:
        if run is None:
            _err(f"Run {run_id} has no readable record.")
            return 1
        status = run.status
        if status in RESUMABLE:
            _note_thrash_resume(run.units_repo, run_id, now)
            run.status = "running"
            run.draining_since = None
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


def resume(ident: str, now: float) -> int:
    """Resume a run by its id, or by the id of a session in it.

    A session bound to a paused run resumes the whole run, so the run is
    never left paused behind a session that says it resumed.
    """
    if load_run(ident) is not None:
        return _resume_run(ident, now)
    session = load_session(ident)
    if session is None:
        _err(session_problem(ident) or f"No run or session {ident}.")
        return 1
    run = load_run(session.run_id) if session.run_id is not None else None
    if run is not None and run.status in RESUMABLE:
        return _resume_run(run.id, now)
    if run is not None and run.status == "ended":
        _err(
            f"Run {run.id} has ended. Session {ident} stays detached until the "
            "owner's next prompt or a new agent-ops start."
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


def end(run_id: str) -> int:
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


def list_runs(now: float, *, json_out: bool = False) -> int:
    runs = all_runs()
    if json_out:
        _out(summary_format.format_json(runs, now))
    else:
        lines = (summary_format.format_list_line(run, now) for run in runs)
        _out("\n".join(lines) or "No runs.")
    return 0
