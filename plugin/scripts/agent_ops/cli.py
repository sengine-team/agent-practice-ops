"""The ``agent-ops`` command: declare, inspect, resume and end runs.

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
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    clean_cli,
    codex_hook_incidents,
    codex_trust_cli,
    config,
    decisions_cli,
    division_status,
    fleet,
    garden,
    handoffs_cli,
    oversee,
    paths,
    summary_format,
    units,
)
from agent_ops.cli_divisions import (
    cmd_divisions,
    dispatch_brief,
    register_commands,
)
from agent_ops.cli_io import err as _err
from agent_ops.cli_io import out as _out
from agent_ops.cli_parallel import (
    BootstrapOpts,
    cmd_bootstrap,
    cmd_claim,
    cmd_consult_record,
    cmd_drain,
    cmd_integrate,
    cmd_integrator_reset,
    cmd_mode,
    cmd_need,
    cmd_release,
    cmd_spawn,
    cmd_tick,
    cmd_tick_dispatches,
    cmd_tick_schedule,
    cmd_units_block,
    cmd_units_check,
    cmd_units_done,
    cmd_units_init,
    cmd_units_restore,
    cmd_units_unblock,
    perm_spec,
)
from agent_ops.commands import make_runner
from agent_ops.decide import owner_prompt
from agent_ops.declare import DEFAULT_DRAIN_GRACE_S, describe, parse_short
from agent_ops.handoffs_cli import configure_handoff_parser, dispatch_handoff
from agent_ops.jsontypes import loads_object
from agent_ops.quota_select import OverrideError, SelectContext, select_host
from agent_ops.runs import (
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
from agent_ops.spawn import KINDS
from agent_ops.tiers import MODES
from agent_ops.titles import run_title

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence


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
    units_command: str
    plan: str
    unit: str
    claim_unit: str | None
    kind: str | None
    model: str | None
    keep_going: bool
    checks: list[str] | None
    integrator_command: str
    report: bool
    grace: float
    reason: str
    verdict: str
    note: str
    consult_command: str
    dry_run: bool
    mode: str
    base: str | None
    tick: bool
    spawn_route: bool
    focus: bool
    top_only: bool
    cwd: str | None
    title: str
    description: str
    json_out: bool
    permissions: str | None
    handoff: str
    repos: list[str] | None
    output: str | None
    notify: bool
    division: str | None
    refresh: bool
    max_age: str


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-ops", description="Declare and manage unattended agent runs."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="declare a run, such as: start 8h fix it")
    _ = start.add_argument("words", nargs="+", help="length, then the goal")
    _ = start.add_argument("--title", "--name", dest="title", default="")
    _ = start.add_argument("--description", "--desc", dest="description", default="")
    _ = start.add_argument("--plan", default="", help="load ## Units from this plan")
    _ = start.add_argument("--tick", action="store_true", help="run initial tick")
    _ = start.add_argument("--handoff", default="", help="standing build order id")
    _ = start.add_argument("--spawn-route", action="store_true")
    _ = start.add_argument("--kind", choices=KINDS, help="route and tick host")
    _ = start.add_argument("--model", help="native model ID for route and workers")
    _ = start.add_argument("--permissions", choices=config.PERMISSION_LEVELS)
    status = sub.add_parser("status", help="show one run, or every live run")
    _ = status.add_argument("id", nargs="?")
    _ = status.add_argument("--json", dest="json_out", action="store_true")
    resume = sub.add_parser("resume", help="resume a paused run or session")
    _ = resume.add_argument("id")
    end = sub.add_parser("end", help="end a run")
    _ = end.add_argument("id")
    list_cmd = sub.add_parser("list", help="list every run, newest first")
    _ = list_cmd.add_argument("--json", dest="json_out", action="store_true")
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
    block = unit_sub.add_parser("block", help="mark a unit blocked with a reason")
    _ = block.add_argument("unit")
    _ = block.add_argument("--reason", required=True)
    consult_cmd = sub.add_parser("consult", help="record technical consult rulings")
    consult_sub = consult_cmd.add_subparsers(dest="consult_command", required=True)
    rec = consult_sub.add_parser("record", help="record approve or block for a unit")
    _ = rec.add_argument("unit")
    _ = rec.add_argument("--verdict", choices=("approve", "block"), required=True)
    _ = rec.add_argument("--note", default="")
    tick_cmd = sub.add_parser("tick", help="run one deterministic T0 dispatch pass")
    _ = tick_cmd.add_argument("id", nargs="?")
    _ = tick_cmd.add_argument("--dry-run", action="store_true")
    _ = tick_cmd.add_argument("--wake", action="store_true")
    _ = sub.add_parser("tick-schedule", help="queue ticks via the user systemd manager")
    _ = sub.add_parser("tick-dispatches", help="integrate finished build dispatches")
    mode_cmd = sub.add_parser("mode", help="bind this session to an execution mode")
    _ = mode_cmd.add_argument("mode", choices=MODES)
    claim = sub.add_parser("claim", help="claim a unit for this session")
    _ = claim.add_argument("claim_unit", nargs="?", metavar="unit")
    _ = sub.add_parser("release", help="give up this session's claim")
    need = sub.add_parser("need", help="note in the ledger what the unit needs")
    _ = need.add_argument("words", nargs="+", help="what is needed")
    spawn = sub.add_parser("spawn", help="start a worker for a unit in herdr")
    _ = spawn.add_argument("unit")
    _ = spawn.add_argument("--kind", choices=KINDS, default=None)
    _ = spawn.add_argument("--permissions", choices=config.PERMISSION_LEVELS)
    _ = spawn.add_argument(
        "--resume", action="store_true", help="send brief after prompt"
    )
    merge = sub.add_parser("integrate", help="merge done units, producers first")
    _ = merge.add_argument("--continue", dest="keep_going", action="store_true")
    _ = merge.add_argument("--check", dest="checks", action="append", metavar="CMD")
    _ = merge.add_argument("--base", default=None, help="integration base git ref")
    wind = sub.add_parser("drain", help="tell workers to commit WIP and stop")
    _ = wind.add_argument("id", help="the run id")
    _ = wind.add_argument("--grace", type=float, default=DEFAULT_DRAIN_GRACE_S)
    _ = wind.add_argument(
        "--report", action="store_true", help="list and message holdouts"
    )
    _ = wind.add_argument("--wake", action="store_true", help="type into resting panes")
    role = sub.add_parser("integrator", help="the run's integrator session")
    role_sub = role.add_subparsers(dest="integrator_command", required=True)
    reset = role_sub.add_parser(
        "reset", help="clear the integrator session (owner's terminal only)"
    )
    _ = reset.add_argument("id", help="the run id")
    oversee.register_oversee_commands(sub, KINDS)
    division_status.add_report_flags(register_commands(sub))
    clean_cli.configure_clean_parser(sub.add_parser("clean", help="clean worker panes"))
    configure_handoff_parser(
        sub.add_parser("handoff", help="queue or deliver handoffs")
    )
    incidents = sub.add_parser(
        "codex-hook-incidents", help="record hook failures across live Codex panes"
    )
    operation = incidents.add_mutually_exclusive_group()
    _ = operation.add_argument(
        "--events", help="attribute failures from app-server JSONL"
    )
    _ = operation.add_argument(
        "--resume-pane", help="prepare a same-transcript resume for an idle pane"
    )
    decisions_cli.register(sub.add_parser("decisions", help="manage Herdr decisions"))
    garden.configure_parser(
        sub.add_parser("garden", help="run read-only trace/sprawl/docs digest")
    )
    codex_trust_cli.register(sub)
    return parser


def _start(args: _Args, now: float, cwd: str) -> int:
    try:
        run = parse_short(" ".join(args.words), now)
        handoffs_cli.require_open_order(args.handoff)
    except ValueError as exc:
        _err(str(exc))
        return 2
    if args.description.strip():
        run.goal = args.description.strip()
    if Path(cwd).is_dir():
        top = units.git_toplevel(Path(cwd))
        if top is not None:
            run.repos = [str(units.main_checkout(top))]
    run.title = args.title.strip() or run_title(run)
    run.worker_kind = args.kind
    run.worker_model = args.model
    if run.worker_model and run.worker_kind is None:
        run.worker_kind, _ = select_host(
            SelectContext("build", environ=os.environ, herdr=make_runner("herdr"))
        )
    create_run(run)
    linked = handoffs_cli.link_standing_order(args.handoff, run.id)
    if not args.spawn_route:
        bind_pending(run, cwd, secrets.token_hex(8), now=now)
    log_event(
        "declare",
        run=run.id,
        title=run.title,
        goal=run.goal,
        deadline=run.deadline,
        cwd=cwd,
    )
    _out(describe(run))
    if not args.spawn_route:
        _out(PENDING_LINE)
    _out(f"Optional, to bind a new session instead: export {ENV_RUN_ID}={run.id}")
    if args.plan or args.spawn_route:
        return (
            cmd_bootstrap(
                BootstrapOpts(
                    run.id,
                    args.plan,
                    cwd,
                    now,
                    tick=args.tick,
                    spawn_route=args.spawn_route,
                    permissions=args.permissions,
                )
            )
            or linked
        )
    return linked


def _status(run_id: str | None, now: float, *, json_out: bool = False) -> int:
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


def _list(now: float, *, json_out: bool = False) -> int:
    runs = all_runs()
    if json_out:
        _out(summary_format.format_json(runs, now))
    else:
        _out(
            "\n".join(summary_format.format_list_line(run, now) for run in runs)
            or "No runs."
        )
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


def _here(cwd: str | None) -> str:
    return cwd if cwd is not None else str(Path.cwd())


# Each handler takes the parsed arguments, the moment, and the cwd given to
# ``main`` (None for the process's own). The names are looked up when a
# command runs, so a test may replace one.
type _Handler = Callable[[_Args, float, str | None], int]

_COMMANDS: Mapping[str, _Handler] = {
    "start": lambda a, m, c: _start(a, m, _here(c)),
    "status": lambda a, m, _c: _status(a.id, m, json_out=a.json_out),
    "resume": lambda a, m, _c: _resume(a.id or "", m),
    "end": lambda a, _m, _c: _end(a.id or ""),
    "list": lambda a, m, _c: _list(m, json_out=a.json_out),
    "claim": lambda a, m, c: cmd_claim(a.claim_unit, _here(c), os.environ, m),
    "release": lambda _a, m, _c: cmd_release(os.environ, m),
    "need": lambda a, m, _c: cmd_need(a.words, os.environ, m),
    "spawn": lambda a, m, _c: cmd_spawn(
        a.unit,
        a.kind,
        a.resume,
        os.environ,
        m,
        make_runner,
        permissions=a.permissions,
    ),
    "integrate": lambda a, m, _c: cmd_integrate(
        a.checks, a.keep_going, os.environ, m, base_ref=a.base
    ),
    "drain": lambda a, m, _c: cmd_drain(a.id or "", a.grace, a.report, m, wake=a.wake),
    "integrator": lambda a, _m, _c: cmd_integrator_reset(a.id or "", os.environ),
    "units": lambda a, m, c: _units_command(a, m, c),
    "consult": lambda a, m, _c: cmd_consult_record(
        a.unit,
        "approve" if a.verdict == "approve" else "block",
        a.note,
        os.environ,
        m,
    ),
    "tick": lambda a, m, _c: cmd_tick(a.id or "", a.dry_run, a.wake, os.environ, m),
    "tick-schedule": lambda _a, m, _c: cmd_tick_schedule(m),
    "tick-dispatches": lambda _a, _m, _c: cmd_tick_dispatches(),
    "mode": lambda a, _m, _c: cmd_mode(a.mode, os.environ),
    "oversee": lambda a, _m, _c: oversee.cmd_oversee_args(a, perm_spec),
    "dispatch": lambda a, _m, _c: oversee.cmd_dispatch_args(a, perm_spec),
    "layout": lambda a, _m, _c: oversee.cmd_layout_args(a),
    "divisions": lambda a, _m, _c: (
        division_status.cmd_divisions_report(a)
        if a.report
        else cmd_divisions(json_out=a.json_out)
    ),
    "brief": lambda a, m, _c: dispatch_brief(a, m),
    "clean": lambda a, _m, _c: clean_cli.cmd_clean_args(a),
    "handoff": lambda a, m, _c: dispatch_handoff(a, m),
    "codex-hook-incidents": lambda a, m, _c: codex_hook_incidents.tick(a, m),
    "decisions": lambda a, m, _c: decisions_cli.run_command(a, m, _out, _err),
    "garden": lambda a, _m, _c: garden.cmd_garden_args(a),
    "trust-codex-hooks": lambda a, _m, _c: codex_trust_cli.cmd_args(a),
}

_UNITS_COMMANDS: Mapping[str, _Handler] = {
    "init": lambda a, _m, c: cmd_units_init(a.plan, _here(c), os.environ),
    "check": lambda _a, _m, _c: cmd_units_check(os.environ),
    "restore": lambda _a, m, _c: cmd_units_restore(os.environ, m),
    "unblock": lambda a, m, _c: cmd_units_unblock(a.unit, os.environ, m),
    "block": lambda a, m, _c: cmd_units_block(a.unit, a.reason, os.environ, m),
}


def _units_done_command(args: _Args, moment: float, cwd: str | None) -> int:
    return cmd_units_done(args.unit, _here(cwd), os.environ, moment)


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
    """Run one ``agent-ops`` command and return its exit code."""
    args = _parser().parse_args(argv, namespace=_Args())
    moment = time.time() if now is None else now
    try:
        return _COMMANDS.get(args.command, _events_command)(args, moment, cwd)
    except OverrideError as exc:
        _err(str(exc))
        return 1
