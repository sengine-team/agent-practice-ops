"""The Agent Ops command line for run, worker and division operations."""

from __future__ import annotations

import argparse
import os
import re
import secrets
import time
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    artifact_store,
    build_monitor,
    chat_cli,
    clean_cli,
    codegraph_cli,
    codex_hook_incidents,
    codex_trust_cli,
    config,
    consolidate_cli,
    dashboard_http,
    dashboard_tui,
    decisions_cli,
    desk_cli,
    dispatch_cleanup,
    dispatch_queue,
    division_pause,
    division_status,
    events_view,
    garden,
    handoffs_cli,
    hook_change_cli,
    host_clean_cli,
    merge_holds_cli,
    offload_cli,
    ops_telemetry,
    oversee,
    owner_direct,
    paths,
    pipeline_cli,
    preempt_cli,
    recipe_exec,
    release_fleet,
    routing_trial,
    scope_publish,
    token_usage,
    transcript_archive_cli,
    verification_cli,
)
from agent_ops import cli_parallel as par
from agent_ops import message_cli as msg
from agent_ops import prebrief_audit as prebrief
from agent_ops import summary_format as summary_format
from agent_ops.auth_status import command as auth_cmd
from agent_ops.cli_divisions import register_commands
from agent_ops.cli_io import err as _err
from agent_ops.cli_io import out as _out
from agent_ops.cli_runs import LIVE as LIVE
from agent_ops.cli_runs import RESUMABLE as RESUMABLE
from agent_ops.commands import make_runner
from agent_ops.declare import DEFAULT_DRAIN_GRACE_S
from agent_ops.maintenance.cli import configure_parser as configure_maintenance
from agent_ops.spawn import KINDS
from agent_ops.tiers import MODES

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops import briefs


PENDING_LINE = "Bound when this session's next tool call runs."
_SINCE = re.compile(r"(\d+(?:\.\d+)?)([smhd])", re.IGNORECASE)
_UNIT_SECONDS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


if TYPE_CHECKING:

    class _Args(build_monitor.Arguments, release_fleet.Arguments):
        """Typed results; each subcommand sets only the fields it defines."""

        telemetry_action: str
        accounting: Path | None
        scope_dispatch: str
        scope_result: str
        scope_note: str
        tip: str
        consolidate_apply: bool
        consolidate_command: str | None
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
        owner_said: str | None
        hold_cmd: str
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

else:

    class _Args(argparse.Namespace):
        pass


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-ops", description="Declare and manage unattended agent runs."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    artifact_store.register(
        sub.add_parser("artifact", help="verify or copy a scratch artifact")
    )
    telemetry = sub.add_parser("telemetry", help="Manage opt-in performance samples")
    _ = telemetry.add_argument(
        "telemetry_action",
        choices=("provision", "rotate", "report", "services", "ticks", "costs"),
    )
    _ = telemetry.add_argument(
        "--accounting",
        type=Path,
        help="Service JSONL for services or journalctl -o cat output for ticks. Costs updates the 30-day tick history from the local journal",
    )
    routing_trial.register(
        sub.add_parser("routing-trial", help="Record offline model comparisons")
    )
    build_monitor.register(
        sub.add_parser("build-progress", help="Track concurrent dispatch builds")
    )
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
    codegraph_cli.configure_parser(
        sub.add_parser("codegraph", help="inspect one Git worktree with CodeGraph")
    )
    status = sub.add_parser("status", help="show one run, or every live run")
    _ = status.add_argument("id", nargs="?")
    _ = status.add_argument("--json", dest="json_out", action="store_true")
    resume = sub.add_parser(
        "resume", help="resume a paused run, session, or preemption"
    )
    _ = resume.add_argument("id", nargs="?")
    preempt_cli.add_resume_flags(resume)
    _ = sub.add_parser("workshop-health", help="check workshop systemd units")
    preempt_cli.register(sub)
    end = sub.add_parser("end", help="end a run")
    _ = end.add_argument("id")
    list_cmd = sub.add_parser("list", help="list every run, newest first")
    _ = list_cmd.add_argument("--json", dest="json_out", action="store_true")
    events = sub.add_parser("events", help="print actionable logged events")
    events_view.configure_events_parser(events)
    verification_cli.configure_subparsers(sub)
    unit_cmd = sub.add_parser("units", help="the units of a parallel run")
    unit_sub = unit_cmd.add_subparsers(dest="units_command", required=True)
    init = unit_sub.add_parser("init", help="write units.json from a plan")
    _ = init.add_argument("plan", help="the plan file with a ## Units table")
    _ = unit_sub.add_parser("check", help="list changes since approval")
    _ = unit_sub.add_parser("restore", help="rewrite units.json from the approval")
    scope_publish.register(
        unit_sub.add_parser("scope", help="review and publish exact unit files")
    )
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
    release_fleet.register(
        sub.add_parser(
            "release", help="give up this session's claim or manage a fleet release"
        )
    )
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
    owner_direct.add_option(reset)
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
        clients.add_parser("serve", help="serve the dashboard"),
        config_file=paths.config_file(),
    )
    dashboard_tui.register(clients.add_parser("tui", help="open the dashboard"))
    decisions_cli.register(sub.add_parser("decisions", help="manage Herdr decisions"))
    consolidate_cli.configure_parser(
        sub.add_parser("consolidate", help="preview or consolidate duplicate records")
    )
    garden.configure_parser(
        sub.add_parser("garden", help="run read-only trace/sprawl/docs digest")
    )
    auth_cmd.configure_parser(sub.add_parser("auth", help="agent sign-in status"))
    offload_cli.configure_parser(
        sub.add_parser("offload", help="list and toggle portable offload hosts")
    )
    dispatch_queue.register(sub)
    merge_holds_cli.register(sub)
    hook_change_cli.register(sub)
    report = sub.add_parser("scope", help="record a lead verdict on a scope report")
    verdict = report.add_subparsers(required=True).add_parser("verdict")
    _ = verdict.add_argument("scope_dispatch")
    _ = verdict.add_argument("--tip", required=True)
    _ = verdict.add_argument("scope_result", choices=("correct", "false"))
    _ = verdict.add_argument("--note", dest="scope_note", default="")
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
    from agent_ops import units
    from agent_ops.declare import describe, parse_short
    from agent_ops.quota_desks import check_codex_config
    from agent_ops.quota_select import SelectContext, select_host
    from agent_ops.runs import ENV_RUN_ID, bind_pending, create_run, log_event
    from agent_ops.titles import run_title

    try:
        run = parse_short(" ".join(args.words), now)
        handoffs_cli.require_open_order(args.handoff)
        check_codex_config(args.kind, args.codex_config)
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


def _refile_brief(existing: briefs.Brief, created: briefs.Brief) -> briefs.Brief | None:
    """Fold a refiled brief into its open match, keeping the match's ID."""
    refiled = consolidate_cli.refiled_summary(existing, created)
    if refiled is None:
        return None
    summary, entries = refiled
    return replace(existing, summary=summary, entries=entries)


def _consolidate(args: _Args, now: float) -> int:
    from agent_ops import brief_records, divisions

    division = args.division
    config = (
        divisions.find_division(division, divisions.load_divisions())
        if division
        else None
    )
    options = consolidate_cli.Options(
        config.name if config else division,
        args.consolidate_command,
        args.consolidate_apply,
        str(getattr(args, "receipt_id", "")),
    )
    return consolidate_cli.run(
        divisions.state_path(), brief_records.brief_from_json, now, options
    )


def _division_pause_cmd(args: _Args) -> int:
    from agent_ops import workshop_health

    status = division_pause.cmd_args(args)
    if status == 0 and args.pause_cmd == "resume":
        _ = workshop_health.report(workshop_health.stderr, include_watchdog=True)
    return status


def _resume_cmd(args: _Args, moment: float) -> int:
    from agent_ops.cli_runs import resume as _resume

    if args.preempted:
        return preempt_cli.cmd_resume_preempted(args, moment, _out)
    if not args.id:
        _err("agent-ops resume: provide a run/session id or --preempted.")
        return 2
    return _resume(args.id, moment)


def _file_dispatch_archive_evidence(
    ident: str,
    row: Mapping[str, object],
    repo: Path,
    archive: Path,
    evidence: str,
) -> str:
    from agent_ops import briefs, offload

    remote_status = offload.return_statuses(repo).get(ident)
    machine = row.get("machine")
    if machine == "local" and remote_status is not None:
        raise ValueError(f"{ident} has an offload record")
    if remote_status == "active":
        raise ValueError(f"{ident} has an active offload record")
    division = row.get("division")
    if not isinstance(division, str) or not division.strip():
        raise ValueError(f"{ident} has no recorded division")
    if machine == "local":
        detail = (
            "The local record has empty agent, agent kind and pane fields. "
            f"No dispatch prompt, worktree record or offload record exists for {ident}."
        )
    else:
        detail = (
            f"Remote launch record on {machine} "
            f"(offload status: {remote_status or 'none'})."
        )
    summary = (
        f"Requested archive destination: {archive}. {detail} "
        f"Operator evidence: {evidence.strip()}"
    )
    filed = briefs.add_brief(
        briefs.BriefInput(
            division,
            f"Archive evidence for {ident}",
            summary,
            "info",
            str(repo),
            ident,
            notify=False,
        ),
        reuse_open=True,
    )
    return filed.id


def _maintenance(args: argparse.Namespace) -> int:
    """Run maintenance; the nightly all-repo run also reports release drift."""
    from agent_ops import briefs, release_drift
    from agent_ops.maintenance.cli import cmd_args as maintenance_cmd

    code = maintenance_cmd(args)
    if getattr(args, "all_repos", False) and not getattr(args, "dry_run", False):
        for title, summary in release_drift.nightly_alerts():
            _ = briefs.add_brief(
                briefs.BriefInput("agent-practice", title, summary, "info", "", ""),
                reuse_open=True,
            )
    return code


def _dispatch_archive(args: argparse.Namespace) -> int:
    from agent_ops import divisions, offload

    if denied := divisions.require_orchestrator(os.environ):
        _err(f"agent-ops: {denied}")
        return 1
    return dispatch_cleanup.cmd_archive_args(
        args, _file_dispatch_archive_evidence, offload.return_statuses
    )


def _telemetry_cmd(args: _Args) -> int:
    from agent_ops import telemetry_store

    return telemetry_store.command(args.telemetry_action, args.accounting)


def _build_progress_cmd(args: _Args) -> int:
    from agent_ops import dispatch_worktree_store

    return build_monitor.command(
        args, paths.state_dir(), dispatch_worktree_store.build_lifecycles()
    )


def _status_cmd(args: _Args, moment: float) -> int:
    from agent_ops.cli_runs import status as _status

    return _status(args.id, moment, json_out=args.json_out)


def _end_cmd(args: _Args) -> int:
    from agent_ops.cli_runs import end as _end

    return _end(args.id or "")


def _list_cmd(args: _Args, moment: float) -> int:
    from agent_ops.cli_runs import list_runs as _list

    return _list(moment, json_out=args.json_out)


def _dispatch_cmd(args: _Args) -> int:
    from agent_ops import handoffs

    return oversee.cmd_dispatch_args(args, par.perm_spec, handoffs.link_task_handoffs)


def _workshop_health_cmd() -> int:
    from agent_ops import workshop_health

    return workshop_health.report(workshop_health.stderr)


def _divisions_cmd(args: _Args) -> int:
    if args.pause_cmd:
        return _division_pause_cmd(args)
    if args.report:
        return division_status.cmd_divisions_report(args)
    from agent_ops.cli_divisions import cmd_divisions

    return cmd_divisions(json_out=args.json_out)


def _brief_cmd(args: _Args, moment: float) -> int:
    if args.brief_command == "audit":
        from agent_ops import brief_audit

        return brief_audit.command(args)
    from agent_ops.cli_divisions import dispatch_brief

    return dispatch_brief(args, moment, _refile_brief)


def _executor_recovery_cmd(moment: float) -> int:
    from agent_ops import executor_recovery

    return executor_recovery.tick(moment)


def _decisions_cmd(args: _Args, moment: float) -> int:
    from agent_ops.runs import log_event

    return desk_cli.decisions(
        lambda: decisions_cli.run_command(args, moment, _out, _err, log_event),
        args,
        moment,
    )


def _check_worker_cmd(args: _Args, cwd: str | None) -> int:
    from agent_ops.commands import receipts_enforced, verify_receipt

    return prebrief.cmd_args(
        args,
        _here(cwd),
        verify=verify_receipt,
        enforce=receipts_enforced(paths.config_file()),
    )


_COMMANDS: Mapping[str, _Handler] = {
    "codegraph": lambda a, _m, c: codegraph_cli.cmd_args(a, Path(_here(c))),
    "artifact": lambda a, _m, _c: artifact_store.command(a),
    "telemetry": lambda a, _m, _c: _telemetry_cmd(a),
    "routing-trial": lambda a, _m, _c: routing_trial.command(a),
    "build-progress": lambda a, _m, _c: _build_progress_cmd(a),
    "start": lambda a, m, c: desk_cli.start_cmd(_start, a, m, _here(c)),
    "status": lambda a, m, _c: _status_cmd(a, m),
    "pause": lambda a, m, _c: preempt_cli.cmd_pause(a, m, _out, _err),
    "resume": lambda a, m, _c: _resume_cmd(a, m),
    "end": lambda a, _m, _c: _end_cmd(a),
    "list": lambda a, m, _c: _list_cmd(a, m),
    "claim": lambda a, m, c: par.cmd_claim(a.claim_unit, _here(c), os.environ, m),
    "release": lambda a, m, c: (
        release_fleet.command(a, paths.state_dir(), Path(_here(c)))
        if a.release_action
        else par.cmd_release(os.environ, m)
    ),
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
    "integrator": lambda a, _m, _c: par.cmd_integrator_reset(
        a.id or "", os.environ, a.owner_said
    ),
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
    "oversee": lambda a, m, _c: desk_cli.oversee_cmd(
        a, par.perm_spec, m, chat_cli.owner_chat_hook(par.perm_spec)
    ),
    "dispatch-batch": lambda a, _m, _c: oversee.cmd_batch(preview=a.dry_run),
    "dispatch": lambda a, _m, _c: _dispatch_cmd(a),
    "layout": lambda a, _m, _c: oversee.cmd_layout_args(a),
    "relabel": lambda a, _m, _c: oversee.cmd_relabel_args(a),
    "workshop-health": lambda _a, _m, _c: _workshop_health_cmd(),
    "divisions": lambda a, _m, _c: _divisions_cmd(a),
    "brief": lambda a, m, _c: _brief_cmd(a, m),
    "clean": lambda a, _m, _c: clean_cli.cmd_clean_args(
        a, restart_oversee=lambda: oversee.cmd_oversee(oversee.OverseeOptions())
    ),
    "host-clean": lambda a, _m, _c: host_clean_cli.cmd_args(a),
    "dispatch-retire": lambda a, _m, _c: dispatch_cleanup.cmd_retire(a),
    "dispatch-cleanup": lambda a, _m, _c: dispatch_cleanup.cmd_args(a),
    "dispatch-archive": lambda a, _m, _c: _dispatch_archive(a),
    "handoff": lambda a, m, _: msg.handoff(
        partial(
            handoffs_cli.run,
            refile=consolidate_cli.refile_handoff,
            check_notice=decisions_cli.inspection_notice_state,
        ),
        a,
        m,
        desk_cli.notify,
    ),
    "pipeline": lambda a, _m, _c: pipeline_cli.cmd_pipeline_args(a, par.perm_spec),
    "codex-hook-incidents": lambda a, m, _c: codex_hook_incidents.tick(a, m),
    "executor-recovery": lambda _a, m, _c: _executor_recovery_cmd(m),
    "dashboard": lambda a, _m, _c: a.dashboard_handler(a),
    "decisions": lambda a, m, _: _decisions_cmd(a, m),
    "consolidate": lambda a, m, _c: _consolidate(a, m),
    "garden": lambda a, m, _c: desk_cli.garden(
        garden.cmd_garden_args,
        a,
        m,
        partial(handoffs_cli.deliver_pending, decisions_cli.inspection_notice_state),
    ),
    "offload": lambda a, _m, _c: offload_cli.cmd_args(a),
    "plan": lambda a, _m, c: verification_cli.cmd(a, Path(_here(c))),
    "verify": lambda a, _m, c: verification_cli.cmd_verify(a, Path(_here(c))),
    "verify-batch": lambda a, _m, c: verification_cli.cmd_verify_batch(
        a, Path(_here(c))
    ),
    "auth": lambda a, _m, _c: auth_cmd.cmd_args(a),
    "dispatch-queue": lambda a, _m, _c: dispatch_queue.cmd_args(a, par.perm_spec),
    "scope": lambda a, m, _c: _scope_verdict(a, m),
    "hold": lambda a, _m, _c: merge_holds_cli.cmd_args(a),
    "hook-change": lambda a, _m, _c: hook_change_cli.cmd_args(a),
    "chat": lambda a, _m, _c: chat_cli.cmd_args(a, par.perm_spec),
    "message": lambda a, m, _c: desk_cli.message(msg.cmd_message, a, m),
    "maintenance": lambda a, _m, _c: _maintenance(a),
    "recipe": lambda a, _m, _c: recipe_exec.cmd_args(a),
    "desks": lambda a, _m, _c: desk_cli.cmd_args(a),
    "transcript-archive": lambda a, m, _c: transcript_archive_cli.cmd_args(
        a, m, config=paths.config_file(), state=paths.state_dir()
    ),
    "usage": lambda a, m, _c: token_usage.cmd_usage_args(a, m),
    "trust-codex-hooks": lambda a, _m, _c: codex_trust_cli.cmd_args(a),
    "check-worker": lambda a, _, c: _check_worker_cmd(a, c),
}

_UNITS_COMMANDS: Mapping[str, _Handler] = {
    "scope": lambda a, _m, _c: scope_publish.command(a),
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
    """Keep caller identity for authorization and release attribution."""
    if getattr(args, "owner_said", None) is not None:
        return True  # The record names the session, and run bindings must show.
    if args.command == "hold":
        return args.hold_cmd in {"release", "retier"}
    return args.command in {"build-progress", "hook-change", "scope"} or (
        args.command == "integrator" and args.integrator_command == "reset"
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    now: float | None = None,
    cwd: str | None = None,
) -> int:
    """Run one ``agent-ops`` command and return its exit code."""
    import sys

    raw = list(sys.argv[1:] if argv is None else argv)
    if raw in (
        ["--version"],
        ["--version", "--json"],
    ):
        return release_fleet.show_version()
    args = _parser().parse_args(argv, namespace=_Args())
    operation = ops_telemetry.TICK_COMMANDS.get(tuple(raw), args.command)
    kind = "job" if operation in ops_telemetry.OPERATIONS["job"] else "cli"
    with ops_telemetry.measure(kind, operation) as sample:
        sample.code = _execute_command(args, now, cwd)
        return sample.code


def _execute_command(args: _Args, now: float | None, cwd: str | None) -> int:
    from agent_ops import briefs, divisions, standing_desk
    from agent_ops.quota_select import OverrideError
    from agent_ops.worker_models import WorkerPolicyError

    moment = time.time() if now is None else now
    with standing_desk.detached_bindings(
        os.environ, enabled=not _must_keep_agent_binding(args)
    ):
        try:
            code = _COMMANDS.get(args.command, _events_command)(args, moment, cwd)
            return oversee.settle_layout(args, code)
        except divisions.StateReadError as exc:
            briefs.report_unreadable(exc)
            return 1
        except (OverrideError, WorkerPolicyError) as exc:
            _err(str(exc))
            return 1


def _scope_verdict(args: _Args, now: float) -> int:
    from agent_ops import build_reports

    reason = build_reports.verdict(
        args.scope_dispatch, args.tip, args.scope_result, args.scope_note, now
    )
    if reason:
        _err(reason)
        return 1
    return 0
