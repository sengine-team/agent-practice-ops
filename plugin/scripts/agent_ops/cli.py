"""The Agent Ops command line for run, worker and division operations."""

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
    chat_cli,
    clean_cli,
    codex_hook_incidents,
    codex_trust_cli,
    config,
    dashboard_http,
    dashboard_tui,
    decisions_cli,
    desk_cli,
    dispatch_cleanup,
    dispatch_queue,
    division_pause,
    division_status,
    events_view,
    executor_recovery,
    fleet,
    garden,
    handoffs,
    handoffs_cli,
    host_clean_cli,
    ledger,
    merge_holds_cli,
    offload_cli,
    oversee,
    paths,
    pipeline_cli,
    preempt_cli,
    recipe_exec,
    standing_desk,
    summary_format,
    token_usage,
    transcript_archive_cli,
    units,
)
from agent_ops import cli_parallel as par
from agent_ops import message_cli as msg
from agent_ops import prebrief_audit as prebrief
from agent_ops.cli_divisions import cmd_divisions, dispatch_brief, register_commands
from agent_ops.cli_io import err as _err
from agent_ops.cli_io import out as _out
from agent_ops.commands import make_runner, receipts_enforced, verify_receipt
from agent_ops.decide import owner_prompt
from agent_ops.declare import DEFAULT_DRAIN_GRACE_S, describe, parse_short
from agent_ops.maintenance.cli import cmd_args as maintenance_cmd
from agent_ops.maintenance.cli import configure_parser as configure_maintenance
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
from agent_ops.worker_models import WorkerPolicyError, codex_config_args

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence


PENDING_LINE = "Bound when this session's next tool call runs."
LIVE = frozenset({"running", "paused", "wrapping-up", "draining"})
RESUMABLE = frozenset({"paused", "draining"})
_SINCE = re.compile(r"(\d+(?:\.\d+)?)([smhd])", re.IGNORECASE)
_UNIT_SECONDS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


class _Args(argparse.Namespace):
    """Typed results; each subcommand sets only the fields it defines."""

    archive_source: Path
    archive_cold_days: float
    archive_apply: bool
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
    codex_config: list[str]
    keep_going: bool
    checks: list[str] | None
    integrator_command: str
    report: bool
    grace: float
    reason: str
    verdict: str
    note: str
    dry_run: bool
    mode: str
    base: str | None
    tick: bool
    spawn_route: bool
    title: str
    description: str
    json_out: bool
    permissions: str | None
    handoff: str
    show_all: bool
    raw: bool
    limit: int | None
    target: str
    subject: str
    body: str
    preempted: bool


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
    _ = start.add_argument(
        "--codex-config",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="repeatable Codex -c override for this run's codex sessions",
    )
    _ = start.add_argument("--permissions", choices=config.PERMISSION_LEVELS)
    status = sub.add_parser("status", help="show one run, or every live run")
    _ = status.add_argument("id", nargs="?")
    _ = status.add_argument("--json", dest="json_out", action="store_true")
    resume = sub.add_parser(
        "resume", help="resume a paused run, session, or preemption"
    )
    _ = resume.add_argument("id", nargs="?")
    preempt_cli.add_resume_flags(resume)
    preempt_cli.register(sub)
    end = sub.add_parser("end", help="end a run")
    _ = end.add_argument("id")
    list_cmd = sub.add_parser("list", help="list every run, newest first")
    _ = list_cmd.add_argument("--json", dest="json_out", action="store_true")
    events = sub.add_parser("events", help="print actionable logged events")
    events_view.configure_events_parser(events)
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
    _ = spawn.add_argument("--resume", action="store_true", help="send brief")
    merge = sub.add_parser("integrate", help="merge done units, producers first")
    _ = merge.add_argument("--continue", dest="keep_going", action="store_true")
    _ = merge.add_argument("--check", dest="checks", action="append", metavar="CMD")
    _ = merge.add_argument("--base", default=None, help="integration base git ref")
    reconcile = sub.add_parser(
        "reconcile-landing", help="record a unit already landed on the target branch"
    )
    _ = reconcile.add_argument("id", metavar="RUN")
    _ = reconcile.add_argument("unit")
    _ = reconcile.add_argument("commit")
    _ = reconcile.add_argument("--receipt", required=True, metavar="BRIEF")
    wind = sub.add_parser("drain", help="tell workers to commit WIP and stop")
    _ = wind.add_argument("id", help="the run id")
    _ = wind.add_argument("--grace", type=float, default=DEFAULT_DRAIN_GRACE_S)
    _ = wind.add_argument(
        "--report", action="store_true", help="list and message holdouts"
    )
    _ = wind.add_argument(
        "--wake", action="store_true", help="queue drain notices in worker inboxes"
    )
    role = sub.add_parser("integrator", help="the run's integrator session")
    role_sub = role.add_subparsers(dest="integrator_command", required=True)
    reset = role_sub.add_parser(
        "reset", help="clear the integrator session (owner's terminal only)"
    )
    _ = reset.add_argument("id", help="the run id")
    oversee.register_oversee_commands(sub, KINDS)
    division_status.add_report_flags(division_pause.register(register_commands(sub)))
    clean_cli.configure_clean_parser(sub.add_parser("clean", help="clean worker panes"))
    host_clean_cli.configure_parser(sub.add_parser("host-clean", help="host cleanup"))
    dispatch_cleanup.register(sub)
    handoffs_cli.configure_handoff_parser(sub.add_parser("handoff", help="handoffs"))
    pipeline_cli.register(sub, KINDS)
    codex_hook_incidents.register(
        sub.add_parser("codex-hook-incidents", help="record live Codex hook failures")
    )
    _ = sub.add_parser("executor-recovery", help="retry transient executor failures")
    dashboard = sub.add_parser("dashboard")
    clients = dashboard.add_subparsers(dest="dashboard_command", required=True)
    dashboard_http.register(
        clients.add_parser("serve", help="serve the read-only dashboard")
    )
    dashboard_tui.register(clients.add_parser("tui", help="open the dashboard"))
    decisions_cli.register(sub.add_parser("decisions", help="manage Herdr decisions"))
    garden.configure_parser(
        sub.add_parser("garden", help="run read-only trace/sprawl/docs digest")
    )
    offload_cli.configure_parser(
        sub.add_parser("offload", help="list and toggle portable offload hosts")
    )
    dispatch_queue.register(sub)
    merge_holds_cli.register(sub)
    desk_cli.register(sub, par.perm_spec)
    chat_cli.register(sub)
    msg.configure_parser(
        sub.add_parser("message", help="send a follow-up, wake, or oversee notice")
    )
    transcript_archive_cli.register(
        sub.add_parser(
            "transcript-archive", help="preview or archive a cold offline transcript"
        )
    )
    token_usage.configure_usage_parser(
        sub.add_parser("usage", help="show token and cache-efficiency telemetry")
    )
    codex_trust_cli.register(sub)
    prebrief.add_parser(sub)
    configure_maintenance(
        sub.add_parser("maintenance", help="repository maintenance checks")
    )
    recipe_exec.bind(sub.add_parser("recipe", help="allowlisted commands"))
    return parser


def _start(args: _Args, now: float, cwd: str) -> int:
    try:
        run = parse_short(" ".join(args.words), now)
        handoffs_cli.require_open_order(args.handoff)
        if args.codex_config:
            _ = codex_config_args(args.kind or "codex", (), args.codex_config)
        plan = None
        if args.plan:
            plan = units.prepare_units(Path(cwd) / args.plan, run.id)
            run.units_repo = str(plan[0])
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
    run.codex_config = list(args.codex_config)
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
    if not (plan or args.spawn_route):
        return linked
    opts = par.BootstrapOpts(
        run.id, plan, cwd, now, args.tick, args.spawn_route, args.permissions
    )
    return par.cmd_bootstrap(opts) or linked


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
        lines = (summary_format.format_list_line(run, now) for run in runs)
        _out("\n".join(lines) or "No runs.")
    return 0


def _cutoff(since: str, now: float) -> float | None:
    match = _SINCE.fullmatch(since.strip())
    if match is not None:
        return now - float(match.group(1)) * _UNIT_SECONDS[match.group(2).lower()]
    try:
        return datetime.fromisoformat(since.strip()).timestamp()
    except ValueError:
        return None


def _here(cwd: str | None) -> str:
    return cwd if cwd is not None else str(Path.cwd())


# Looked up by name when the command runs, so a test may replace one handler.
type _Handler = Callable[[_Args, float, str | None], int]


def _resume_cmd(args: _Args, moment: float) -> int:
    if args.preempted:
        return preempt_cli.cmd_resume_preempted(args, moment, _out)
    if not args.id:
        _err("agent-ops resume: provide a run/session id or --preempted.")
        return 2
    return _resume(args.id, moment)


_COMMANDS: Mapping[str, _Handler] = {
    "start": lambda a, m, c: desk_cli.start_cmd(_start, a, m, _here(c)),
    "status": lambda a, m, _c: _status(a.id, m, json_out=a.json_out),
    "pause": lambda a, m, _c: preempt_cli.cmd_pause(a, m, _out, _err),
    "resume": lambda a, m, _c: _resume_cmd(a, m),
    "end": lambda a, _m, _c: _end(a.id or ""),
    "list": lambda a, m, _c: _list(m, json_out=a.json_out),
    "claim": lambda a, m, c: par.cmd_claim(a.claim_unit, _here(c), os.environ, m),
    "release": lambda _a, m, _c: par.cmd_release(os.environ, m),
    "need": lambda a, m, _c: par.cmd_need(a.words, os.environ, m),
    "spawn": lambda a, m, _c: par.cmd_spawn(
        a.unit, a.kind, a.resume, os.environ, m, make_runner, permissions=a.permissions
    ),
    "integrate": lambda a, m, _c: par.cmd_integrate(
        a.checks, a.keep_going, os.environ, m, base_ref=a.base
    ),
    "reconcile-landing": lambda a, m, _c: par.cmd_reconcile_landing(
        a.id or "", (a.unit, a.commit, a.receipt), os.environ, m
    ),
    "drain": lambda a, m, _c: par.cmd_drain(
        a.id or "", a.grace, a.report, m, wake=a.wake
    ),
    "integrator": lambda a, _m, _c: par.cmd_integrator_reset(a.id or "", os.environ),
    "units": lambda a, m, c: _UNITS_COMMANDS[a.units_command](a, m, c),
    "consult": lambda a, m, _c: par.cmd_consult_record(
        a.unit,
        "approve" if a.verdict == "approve" else "block",
        a.note,
        os.environ,
        m,
    ),
    "tick": lambda a, m, _c: par.cmd_tick(a.id or "", a.dry_run, a.wake, os.environ, m),
    "tick-schedule": lambda _a, m, _c: par.cmd_tick_schedule(m),
    "tick-dispatches": lambda _a, _m, _c: recipe_exec.go(par.cmd_tick_dispatches, _out),
    "mode": lambda a, _m, _c: par.cmd_mode(a.mode, os.environ),
    "oversee": lambda a, m, _c: desk_cli.oversee_cmd(a, par.perm_spec, m),
    "dispatch": lambda a, _m, _c: oversee.cmd_dispatch_args(
        a, par.perm_spec, handoffs.link_task_handoffs
    ),
    "layout": lambda a, _m, _c: oversee.cmd_layout_args(a),
    "relabel": lambda a, _m, _c: oversee.cmd_relabel_args(a),
    "divisions": lambda a, _m, _c: (
        division_pause.cmd_args(a)
        if a.pause_cmd
        else division_status.cmd_divisions_report(a)
        if a.report
        else cmd_divisions(json_out=a.json_out)
    ),
    "brief": lambda a, m, _c: dispatch_brief(a, m),
    "clean": lambda a, _m, _c: clean_cli.cmd_clean_args(
        a, restart_oversee=lambda: oversee.cmd_oversee(oversee.OverseeOptions())
    ),
    "host-clean": lambda a, _m, _c: host_clean_cli.cmd_args(a),
    "dispatch-cleanup": lambda a, _m, _c: dispatch_cleanup.cmd_args(a),
    "handoff": lambda a, m, _: msg.handoff(handoffs_cli.run, a, m, desk_cli.notify),
    "pipeline": lambda a, _m, _c: pipeline_cli.cmd_pipeline_args(a, par.perm_spec),
    "codex-hook-incidents": lambda a, m, _c: codex_hook_incidents.tick(a, m),
    "executor-recovery": lambda _a, m, _c: executor_recovery.tick(m),
    "dashboard": lambda a, _m, _c: a.dashboard_handler(a),
    "decisions": lambda a, m, _: desk_cli.decisions(
        lambda: decisions_cli.run_command(a, m, _out, _err, log_event), a, m
    ),
    "garden": lambda a, m, _c: desk_cli.garden(
        garden.cmd_garden_args, a, m, handoffs_cli.deliver_pending
    ),
    "offload": lambda a, _m, _c: offload_cli.cmd_args(a),
    "dispatch-queue": lambda a, _m, _c: dispatch_queue.cmd_args(a, par.perm_spec),
    "hold": lambda a, _m, _c: merge_holds_cli.cmd_args(a),
    "chat": lambda a, _m, _c: chat_cli.cmd_args(a, par.perm_spec),
    "message": lambda a, m, _c: desk_cli.message(msg.cmd_message, a, m),
    "maintenance": lambda a, _m, _c: maintenance_cmd(a),
    "recipe": lambda a, _m, _c: recipe_exec.cmd_args(a),
    "desks": lambda a, _m, _c: desk_cli.cmd_args(a),
    "transcript-archive": lambda a, m, _c: transcript_archive_cli.cmd_args(
        a, m, config=paths.config_file(), state=paths.state_dir()
    ),
    "usage": lambda a, m, _c: token_usage.cmd_usage_args(a, m),
    "trust-codex-hooks": lambda a, _m, _c: codex_trust_cli.cmd_args(a),
    "check-worker": lambda a, _, c: prebrief.cmd_args(
        a,
        _here(c),
        verify=verify_receipt,
        enforce=receipts_enforced(paths.config_file()),
    ),
}

_UNITS_COMMANDS: Mapping[str, _Handler] = {
    "init": lambda a, _m, c: par.cmd_units_init(a.plan, _here(c), os.environ),
    "check": lambda _a, _m, _c: par.cmd_units_check(os.environ),
    "restore": lambda _a, m, _c: par.cmd_units_restore(os.environ, m),
    "unblock": lambda a, m, _c: par.cmd_units_unblock(a.unit, os.environ, m),
    "block": lambda a, m, _c: par.cmd_units_block(a.unit, a.reason, os.environ, m),
    "done": lambda a, m, c: par.cmd_units_done(a.unit, _here(c), os.environ, m),
}


def _events_command(args: _Args, moment: float, _cwd: str | None) -> int:
    code, rendered, err = events_view.run_events(
        args.since,
        events_path=paths.events_file(),
        cutoff_fn=lambda spec: _cutoff(spec, moment),
        view=events_view.list_format.ListView(limit=args.limit, show_all=args.show_all),
        raw_mode=args.raw,
    )
    for line in rendered:
        _out(line)
    if err:
        _err(err)
    return code


def _must_keep_agent_binding(args: _Args) -> bool:
    """Keep identity for a command that refuses agent-initiated calls."""
    return args.command == "integrator" and args.integrator_command == "reset"


def main(
    argv: Sequence[str] | None = None,
    *,
    now: float | None = None,
    cwd: str | None = None,
) -> int:
    """Run one ``agent-ops`` command and return its exit code."""
    args = _parser().parse_args(argv, namespace=_Args())
    moment = time.time() if now is None else now
    with standing_desk.detached_bindings(
        os.environ, enabled=not _must_keep_agent_binding(args)
    ):
        try:
            code = _COMMANDS.get(args.command, _events_command)(args, moment, cwd)
            return oversee.settle_layout(args, code)
        except (OverrideError, WorkerPolicyError) as exc:
            _err(str(exc))
            return 1
