"""The ``agent-runs`` command: declare, inspect, resume and end runs.

``start`` declares a run from the short form, such as ``8h fix the cache`` or
``till 6am finish phase 4``. It cannot bind the session that runs it through
the environment, because a running session's environment is fixed. The hook
binds that session instead when its own shell call printed the new run id,
and a pending note lets one brand-new session in the same folder join.

``units init <plan.md>`` gives the calling session's run its units, from the
plan's ``## Units`` table; ``units check`` lists changes since the owner
approved the plan, ``units restore`` rewrites ``units.json`` from the approved
copy, and ``units done <id>`` runs a unit's check in the current
folder, which must be in the unit's claimed worktree, and marks the unit done
only when it passes. ``units unblock <id>`` puts a blocked unit back to todo.
The run is the one the calling session is bound to, else
``AGENT_RUNS_RUN_ID``.

A worker runs ``claim [unit]`` in its worktree to claim a unit, the first
claimable one when none is named; ``release`` gives its claim up, and
``need <text>`` notes in the run's ledger something it needs from outside
its unit. The calling session is the claim's holder.

``spawn <unit> [--kind claude|codex|grok]`` makes the unit's worktree and
starts a worker for it in herdr, with the run id in its environment. When
the host agent waits on a startup prompt only the owner answers, spawn still
records the spawn; ``spawn <unit> --resume`` sends the brief afterwards.

``integrate [--continue] [--check CMD ...]`` merges done units into the
run's integration branch in its own worktree (see ``integrate``) and records
the calling session as the run's integrator. ``--check`` replaces the
repo-level checks; each unit's approved check always runs. A run keeps one
integrator, never a session that held a claim; ``integrator reset <run>``,
from the owner's plain terminal, clears it.

``drain <run> [--grace S]`` sets a run to draining: workers are told to commit
WIP, release and stop, and no claim or spawn is accepted. ``drain --report
<run> [--wake]`` after the grace period lists the sessions still holding claims
and messages each one, showing collie's receipt (see ``fleet``); ``--wake``
types the message into a resting session. ``status`` shows the one-screen view of a
run with units.

``resume`` and ``end`` are for the owner. Exit codes: 0 done, 1 no such run
or the change is not allowed, 2 bad arguments.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import shlex
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_runs import claims, fleet, ledger, paths, units
from agent_runs.commands import make_runner
from agent_runs.decide import owner_prompt
from agent_runs.declare import DEFAULT_DRAIN_GRACE_S, describe, parse_short
from agent_runs.integrate import (
    IntegrateError,
    integrate,
    integrator_line,
    integrator_refusal,
)
from agent_runs.integrate import describe as merge_line
from agent_runs.jsontypes import loads_object
from agent_runs.runs import (
    ENV_RUN_ID,
    all_runs,
    bind_pending,
    create_run,
    env_run_id,
    load_run,
    load_session,
    locked_run,
    locked_session,
    log_event,
    resolve_session,
)
from agent_runs.spawn import (
    KINDS,
    SpawnError,
    describe_resume,
    parse_kind,
    resume,
    spawn,
)
from agent_runs.spawn import describe as spawn_lines

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_runs.declare import Run

PENDING_LINE = "Bound when this session's next tool call runs."
LIVE = frozenset({"running", "paused", "wrapping-up", "draining"})
RESUMABLE = frozenset({"paused", "draining"})
_SINCE = re.compile(r"(\d+(?:\.\d+)?)([smhd])", re.IGNORECASE)
_UNIT_SECONDS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
# Where a host puts the calling session's id in its shell environment.
SESSION_ENVS = ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")
# Set in any agent's shell or run; `integrator reset` refuses while one is.
OWNER_ONLY_ENVS = (*SESSION_ENVS, ENV_RUN_ID, "AGENT_RUNS_UNIT")


class _Args(argparse.Namespace):
    """Typed results; each subcommand sets only the fields it defines."""

    command: str
    words: list[str]
    id: str | None
    since: str | None
    units_command: str
    plan: str
    unit: str
    claim_unit: str | None
    kind: str
    keep_going: bool
    checks: list[str] | None
    integrator_command: str
    report: bool
    grace: float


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
    unit_cmd = sub.add_parser("units", help="the units of a parallel run")
    unit_sub = unit_cmd.add_subparsers(dest="units_command", required=True)
    init = unit_sub.add_parser("init", help="write units.json from a plan")
    _ = init.add_argument("plan", help="the plan file with a ## Units table")
    _ = unit_sub.add_parser("check", help="list changes since approval")
    _ = unit_sub.add_parser("restore", help="rewrite units.json from the approval")
    done = unit_sub.add_parser("done", help="run a unit's check; done if it passes")
    _ = done.add_argument("unit")
    unblock = unit_sub.add_parser("unblock", help="put a blocked unit back to todo")
    _ = unblock.add_argument("unit")
    claim = sub.add_parser("claim", help="claim a unit for this session")
    _ = claim.add_argument("claim_unit", nargs="?", metavar="unit")
    _ = sub.add_parser("release", help="give up this session's claim")
    need = sub.add_parser("need", help="note in the ledger what the unit needs")
    _ = need.add_argument("words", nargs="+", help="what is needed")
    spawn = sub.add_parser("spawn", help="start a worker for a unit in herdr")
    _ = spawn.add_argument("unit")
    _ = spawn.add_argument("--kind", choices=KINDS, default="claude")
    _ = spawn.add_argument(
        "--resume",
        action="store_true",
        help="send the brief to the unit's recorded agent after a startup prompt",
    )
    merge = sub.add_parser("integrate", help="merge done units, producers first")
    _ = merge.add_argument(
        "--continue",
        dest="keep_going",
        action="store_true",
        help="go on after a unit fails instead of stopping",
    )
    _ = merge.add_argument(
        "--check",
        dest="checks",
        action="append",
        metavar="CMD",
        help="a repo-level check to run after each merge (repeatable); "
        "replaces the default growth-check",
    )
    wind = sub.add_parser(
        "drain", help="tell workers to commit WIP and stop; --report lists holdouts"
    )
    _ = wind.add_argument("id", help="the run id")
    _ = wind.add_argument(
        "--grace",
        type=float,
        default=DEFAULT_DRAIN_GRACE_S,
        help="seconds workers get before --report (default 600)",
    )
    _ = wind.add_argument(
        "--report",
        action="store_true",
        help="after the grace period: list sessions still holding claims and "
        "message each one with WalkyTalky",
    )
    _ = wind.add_argument(
        "--wake",
        action="store_true",
        help="with --report: type the message into a resting session "
        "(collie walky send --wake)",
    )
    role = sub.add_parser("integrator", help="the run's integrator session")
    role_sub = role.add_subparsers(dest="integrator_command", required=True)
    reset = role_sub.add_parser(
        "reset", help="clear the integrator session (owner's terminal only)"
    )
    _ = reset.add_argument("id", help="the run id")
    return parser


def _out(line: str) -> None:
    _ = sys.stdout.write(f"{line}\n")


def _err(line: str) -> None:
    _ = sys.stderr.write(f"agent-runs: {line}\n")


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
    """A plan-2 run prints its four lines; a run with units, the full view."""
    if run.units_repo is not None:
        _out(fleet.status(run.id))
        return
    for line in fleet.run_lines(run):
        _out(line)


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
        _out(f"{run.id}  {run.source:<9} {run.status:<11} {fleet.clock(run.deadline)}")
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
    raw = loads_object(line)
    if raw is None:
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


# --------------------------------------------------------------------- units


def _calling_sessions(environ: Mapping[str, str]) -> list[str]:
    """The calling session's id, as each host's shell variable gives it."""
    found: list[str] = []
    for key in SESSION_ENVS:
        session_id = environ.get(key, "").strip()
        if not session_id:
            continue
        try:
            found.append(resolve_session(session_id))
        except ValueError:
            continue  # not a safe session id, so not one of ours
    return found


def _calling_run(environ: Mapping[str, str]) -> str | None:
    """The run the calling session is bound to, else ``AGENT_RUNS_RUN_ID``."""
    for session_id in _calling_sessions(environ):
        session = load_session(session_id)
        if session is not None and session.run_id is not None:
            return session.run_id
    return env_run_id(environ)


def _units_run(environ: Mapping[str, str]) -> Run | None:
    run_id = _calling_run(environ)
    if run_id is None:
        _err(
            "No run for this session. Bind it with agent-runs start, or "
            f"export {ENV_RUN_ID}=<run id>."
        )
        return None
    run = load_run(run_id)
    if run is None or run.status == "ended":
        _err(f"Run {run_id} is missing or has ended.")
        return None
    return run


def _units_init(plan: str, cwd: str, environ: Mapping[str, str]) -> int:
    run = _units_run(environ)
    if run is None:
        return 1
    try:
        repo, found = units.init_units(
            Path(cwd) / plan, run.id, units_repo=run.units_repo
        )
    except units.InitRefused as exc:
        _err(str(exc))
        return 1
    except ValueError as exc:
        _err(str(exc))
        return 2
    with locked_run(run.id) as saved:
        if saved is None:
            _err(f"Run {run.id} has no readable record.")
            return 1
        if saved.units_repo not in (None, str(repo)):
            _err(f"Run {run.id} got units in {saved.units_repo} meanwhile.")
            return 1
        saved.units_repo = str(repo)
    log_event("units-init", run=run.id, repo=str(repo), plan=found.plan)
    _out(f"Run {run.id}: {len(found.units)} units from {found.plan}.")
    _out("Until the owner approves the plan, edits outside docs/ are denied.")
    _out(f"The owner approves it by typing: {units.approve_phrase(found)}")
    return 0


def _units_check(environ: Mapping[str, str]) -> int:
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        _err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    lines = units.units_check(Path(run.units_repo), run.id)
    for line in lines:
        _out(line)
    if not lines:
        _out("units.json matches the approved plan.")
    return 1 if lines else 0


def _units_restore(environ: Mapping[str, str], now: float) -> int:
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        _err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    repo = Path(run.units_repo)
    restored = units.restore_units(repo, run.id, claims.live_units(repo, run.id, now))
    if restored is None:
        _err(
            f"Run {run.id}: the plan has no approval to restore from. Run "
            "agent-runs units init <plan.md>; the owner then approves it."
        )
        return 1
    _out(f"Run {run.id}: units.json rewritten from the approved copy.")
    for unit in restored.units:
        _out(f"  {unit.id}: {unit.status}")
    return 0


def _done_refusal(
    repo: Path, run_id: str, unit_id: str, cwd: str, sessions: Sequence[str], now: float
) -> str | None:
    """Why ``units done`` may not run here, or None when it may.

    The unit's check runs in its claimed worktree: the unit needs a live
    claim, ``cwd`` must be inside that claim's worktree, and a calling
    session the host names must be the claim's holder. A host with no
    session variable (Grok) is held to the worktree alone.
    """
    held = next(
        (c for c in claims.live_claims(repo, run_id, now) if c.unit == unit_id), None
    )
    if held is None:
        return (
            f"Unit {unit_id} has no live claim. `units done` runs in the claimed "
            "worktree, from the session that holds the claim."
        )
    if sessions and held.holder not in sessions:
        return (
            f"Session {sessions[0]} does not hold unit {unit_id}; session "
            f"{held.holder} does. Only the holder marks it done."
        )
    if not Path(cwd).resolve().is_relative_to(Path(held.worktree).resolve()):
        return (
            f"Run `agent-runs units done {unit_id}` in the claim's worktree "
            f"{held.worktree}, not in {cwd}."
        )
    return None


def _units_done(unit_id: str, cwd: str, environ: Mapping[str, str], now: float) -> int:
    """Run a unit's approved check in ``cwd``; on exit 0 record it and mark
    the unit done. Refused before approval, while the plan is held, and
    outside the session's live claim on the unit (``_done_refusal``)."""
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        _err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    repo = Path(run.units_repo)
    state = units.plan_state(repo, run.id)
    if state.held or state.approval is None:
        _err(f"Run {run.id}: {state.held or 'the plan is not approved.'}")
        return 1
    # The approved copy, never the current file, says what the check is.
    unit = next((u for u in state.approval.units.units if u.id == unit_id), None)
    if unit is None:
        _err(f"Run {run.id} has no unit {unit_id}.")
        return 1
    refused = _done_refusal(repo, run.id, unit_id, cwd, _calling_sessions(environ), now)
    if refused is not None:
        _err(f"Run {run.id}: {refused}")
        return 1
    try:
        code = subprocess.run(unit.check, cwd=cwd, check=False).returncode
    except OSError as exc:
        _err(f"Unit {unit_id}: cannot run its check {unit.check!r}: {exc}")
        return 1
    if code != 0:
        _err(f"Unit {unit_id}: its check failed with exit {code}; not done.")
        return 1
    units.record_done(run.id, unit_id, unit.check, now)
    if not units.set_status(repo, run.id, unit_id, "done"):
        _err(f"Unit {unit_id}: cannot update units.json.")
        return 1
    log_event("unit-done", run=run.id, unit=unit_id, cwd=cwd)
    _out(f"Unit {unit_id} is done.")
    return 0


def _units_unblock(unit_id: str, environ: Mapping[str, str], now: float) -> int:
    """Put a blocked unit back to todo, so it can be claimed and merged again."""
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        _err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    sessions = _calling_sessions(environ)
    by = sessions[0] if sessions else ""
    before = units.unblock(Path(run.units_repo), run.id, unit_id, by, now)
    if before is None:
        _err(f"Run {run.id} has no unit {unit_id}.")
        return 1
    if before != "blocked":
        _err(f"Unit {unit_id} is not blocked; it is {before}.")
        return 1
    _out(
        f"Unit {unit_id} is todo again. Its worker fixes it on its branch and "
        f"runs `agent-runs units done {unit_id}`; `agent-runs spawn {unit_id}` "
        "starts a new worker in the same worktree once no claim holds it."
    )
    return 0


# -------------------------------------------------------------------- claims


def _worker(environ: Mapping[str, str]) -> tuple[Run, Path, str] | None:
    """The run with units, its repo and the calling session; None after
    saying why there is none."""
    run = _units_run(environ)
    if run is None:
        return None
    if run.units_repo is None:
        _err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return None
    sessions = _calling_sessions(environ)
    if not sessions:
        _err(
            "Cannot tell which session is calling: neither "
            f"{' nor '.join(SESSION_ENVS)} is set. The hook claims the unit "
            "named by AGENT_RUNS_UNIT on the session's first call instead."
        )
        return None
    return run, Path(run.units_repo), sessions[0]


def _claim(unit: str | None, cwd: str, environ: Mapping[str, str], now: float) -> int:
    found = _worker(environ)
    if found is None:
        return 1
    run, repo, session = found
    if run.status == "draining":
        _err(f"Run {run.id} is draining. Nothing new is claimed; wind down instead.")
        return 1
    worktree = units.git_toplevel(Path(cwd))
    store = units.store_dir(repo)
    if worktree is None or store is None or units.store_dir(worktree) != store:
        _err(f"{cwd} is not in a worktree of {repo}.")
        return 1
    if unit is None:
        ready = claims.next_claimable(repo, run.id, now)
        if not ready:
            _err(f"Run {run.id}: no unit can be claimed now.")
            return 1
        unit = ready[0]
    base = claims.branch_base(str(worktree), run.id)
    if base is None:
        _err(f"Cannot find the commit {worktree} started from.")
        return 1
    try:
        got = claims.claim(
            repo,
            run.id,
            unit,
            session,
            str(worktree),
            claims.current_branch(str(worktree)),
            now,
            base=base,
        )
    except ValueError as exc:
        _err(str(exc))
        return 2
    if isinstance(got, str):
        _err(
            claims.refusal_text(
                run.id, unit, got, claims.next_claimable(repo, run.id, now)
            )
        )
        return 1
    _out(f"Unit {unit} claimed by session {session} in {worktree}.")
    return 0


def _release(environ: Mapping[str, str], now: float) -> int:
    found = _worker(environ)
    if found is None:
        return 1
    run, repo, session = found
    held = claims.held_by(repo, run.id, session)
    if held is None or not claims.release(repo, run.id, held.unit, session, now):
        _err(f"Session {session} holds no claim in run {run.id}.")
        return 1
    _out(f"Unit {held.unit} released.")
    return 0


def _need(words: Sequence[str], environ: Mapping[str, str], now: float) -> int:
    found = _worker(environ)
    if found is None:
        return 1
    run, repo, session = found
    folder = units.units_dir(repo, run.id)
    if folder is None:
        _err(f"{repo} is not a git repo.")
        return 1
    held = claims.held_by(repo, run.id, session)
    text = " ".join(words)
    unit = held.unit if held is not None else None
    ledger.append(folder, "need", now, session=session, unit=unit, text=text)
    _out("Noted in the ledger.")
    return 0


def _spawn(
    unit: str, kind: str, resumed: bool, environ: Mapping[str, str], now: float
) -> int:
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        _err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    if run.status == "draining":
        _err(f"Run {run.id} is draining. No new workers are started.")
        return 1
    repo = Path(run.units_repo)
    if resumed:
        try:
            sent = resume(repo, run.id, unit, make_runner("herdr"), now=now)
        except SpawnError as exc:
            _err(str(exc))
            return 1
        for line in describe_resume(sent):
            _out(line)
        return 0
    chosen = parse_kind(kind)
    if chosen is None:
        _err(f"kind must be one of {', '.join(KINDS)}.")
        return 2
    try:
        result = spawn(
            repo,
            run.id,
            unit,
            chosen,
            make_runner("herdr"),
            make_runner("git"),
            now=now,
        )
    except SpawnError as exc:
        _err(str(exc))
        return 1
    for line in spawn_lines(result):
        _out(line)
    return 0


def _record_integrator(run_id: str, session: str) -> str | None:
    """Make ``session`` the run's integrator under the run lock; why not, or None."""
    with locked_run(run_id) as saved:
        if saved is None:
            return f"Run {run_id} has no readable record."
        previous = saved.integrator_session
        if previous is not None and previous != session:
            return f"Run {run_id} got integrator session {previous} meanwhile."
        saved.integrator_session = session
    if previous != session:
        log_event("integrator", run=run_id, session=session, previous=previous)
    return None


def _integrate(
    checks: Sequence[str] | None,
    keep_going: bool,
    environ: Mapping[str, str],
    now: float,
) -> int:
    """Merge the done units, then record the calling session as integrator.

    The session comes from the host's shell variable; a host without one
    (Grok) is recorded by the hook from the printed ``Integrator for run``
    line. A refused session merges nothing.
    """
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        _err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    repo = Path(run.units_repo)
    repo_checks: list[list[str]] | None = None
    if checks is not None:
        try:
            repo_checks = [shlex.split(text) for text in checks]
        except ValueError as exc:
            _err(f"--check: {exc}")
            return 2
        if not all(repo_checks):
            _err("--check needs a command.")
            return 2
    sessions = _calling_sessions(environ)
    session = sessions[0] if sessions else None
    if session is not None:
        refused = integrator_refusal(repo, run.id, run.integrator_session, session)
        if refused is not None:
            _err(refused)
            return 1
    try:
        results = integrate(repo, run.id, repo_checks, keep_going=keep_going, now=now)
    except IntegrateError as exc:
        _err(str(exc))
        return 1
    if not results:
        _out(f"Run {run.id}: Nothing to merge.")
    for result in results:
        _out(merge_line(result))
    if session is not None:
        refused = _record_integrator(run.id, session)
        if refused is not None:
            _err(refused)
            return 1
    _out(integrator_line(run.id, session))
    return 1 if any(r.outcome == "blocked" for r in results) else 0


def _drain(
    run_id: str, grace_s: float, report: bool, now: float, *, wake: bool = False
) -> int:
    """Start a run's drain, or with ``--report`` list the holdouts."""
    if report:
        for line in fleet.drain_report(run_id, now=now, wake=wake):
            _out(line)
        return 0
    try:
        result = fleet.drain(run_id, grace_s, now=now)
    except fleet.FleetError as exc:
        _err(str(exc))
        return 1
    for line in fleet.drain_lines(result, run_id):
        _out(line)
    return 0


def _integrator_reset(run_id: str, environ: Mapping[str, str]) -> int:
    """Clear a run's integrator session; only from the owner's own terminal."""
    inside = [key for key in OWNER_ONLY_ENVS if environ.get(key, "").strip()]
    if inside:
        _err(
            f"{', '.join(inside)} is set, so this shell belongs to an agent "
            "session or a run. Only the owner resets the integrator, from a "
            "plain terminal."
        )
        return 1
    if load_run(run_id) is None:
        _err(f"No run {run_id}.")
        return 1
    with locked_run(run_id) as run:
        if run is None:
            _err(f"Run {run_id} has no readable record.")
            return 1
        previous = run.integrator_session
        run.integrator_session = None
    log_event("integrator-reset", run=run_id, previous=previous, by="owner")
    _out(
        f"Run {run_id}: integrator session {previous} cleared."
        if previous is not None
        else f"Run {run_id} had no integrator session."
    )
    return 0


def _here(cwd: str | None) -> str:
    return cwd if cwd is not None else str(Path.cwd())


# Each handler takes the parsed arguments, the moment, and the cwd given to
# ``main`` (None for the process's own). The names are looked up when a
# command runs, so a test may replace one.
type _Handler = Callable[[_Args, float, str | None], int]

_COMMANDS: Mapping[str, _Handler] = {
    "start": lambda a, m, c: _start(a.words, m, _here(c)),
    "status": lambda a, _m, _c: _status(a.id),
    "resume": lambda a, m, _c: _resume(a.id or "", m),
    "end": lambda a, _m, _c: _end(a.id or ""),
    "list": lambda _a, _m, _c: _list(),
    "claim": lambda a, m, c: _claim(a.claim_unit, _here(c), os.environ, m),
    "release": lambda _a, m, _c: _release(os.environ, m),
    "need": lambda a, m, _c: _need(a.words, os.environ, m),
    "spawn": lambda a, m, _c: _spawn(a.unit, a.kind, a.resume, os.environ, m),
    "integrate": lambda a, m, _c: _integrate(a.checks, a.keep_going, os.environ, m),
    "drain": lambda a, m, _c: _drain(a.id or "", a.grace, a.report, m, wake=a.wake),
    "integrator": lambda a, _m, _c: _integrator_reset(a.id or "", os.environ),
    "units": lambda a, m, c: _units_command(a, m, c),
}

_UNITS_COMMANDS: Mapping[str, _Handler] = {
    "init": lambda a, _m, c: _units_init(a.plan, _here(c), os.environ),
    "check": lambda _a, _m, _c: _units_check(os.environ),
    "restore": lambda _a, m, _c: _units_restore(os.environ, m),
    "unblock": lambda a, m, _c: _units_unblock(a.unit, os.environ, m),
}


def _units_done_command(args: _Args, moment: float, cwd: str | None) -> int:
    return _units_done(args.unit, _here(cwd), os.environ, moment)


def _units_command(args: _Args, moment: float, cwd: str | None) -> int:
    handler = _UNITS_COMMANDS.get(args.units_command, _units_done_command)
    return handler(args, moment, cwd)


def _events_command(args: _Args, moment: float, _cwd: str | None) -> int:
    return _events(args.since, moment)


def main(
    argv: Sequence[str] | None = None,
    *,
    now: float | None = None,
    cwd: str | None = None,
) -> int:
    """Run one ``agent-runs`` command and return its exit code."""
    args = _parser().parse_args(argv, namespace=_Args())
    moment = time.time() if now is None else now
    return _COMMANDS.get(args.command, _events_command)(args, moment, cwd)
