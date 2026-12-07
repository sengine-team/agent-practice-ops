"""The ``agent-runs`` commands for parallel runs.

Units, claims, spawn, integrate and drain. ``cli`` owns the parser and the
dispatch table and calls these handlers.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_runs import claims, config, dispatch, fleet, ledger, units
from agent_runs.cli_io import err, out
from agent_runs.commands import make_runner
from agent_runs.integrate import (
    IntegrateError,
    integrate,
    integrator_line,
    integrator_refusal,
)
from agent_runs.integrate import describe as merge_line
from agent_runs.runs import (
    ENV_RUN_ID,
    all_runs,
    bind_mode,
    bind_session,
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
    agent_name,
    describe_resume,
    parse_kind,
    project_workspace_label,
    resume,
    spawn,
)
from agent_runs.spawn import describe as spawn_lines

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_runs.commands import Runner
    from agent_runs.declare import Run
    from agent_runs.integrate import MergeResult

# Where a host puts the calling session's id in its shell environment.
SESSION_ENVS = ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")
# Set in any agent's shell or run; `integrator reset` refuses while one is.
OWNER_ONLY_ENVS = (*SESSION_ENVS, ENV_RUN_ID, "AGENT_RUNS_UNIT")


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
        err(
            "No run for this session. Bind it with agent-runs start, or "
            f"export {ENV_RUN_ID}=<run id>."
        )
        return None
    run = load_run(run_id)
    if run is None or run.status == "ended":
        err(f"Run {run_id} is missing or has ended.")
        return None
    return run


def cmd_units_init(plan: str, cwd: str, environ: Mapping[str, str]) -> int:
    run = _units_run(environ)
    if run is None:
        return 1
    try:
        repo, found = units.init_units(
            Path(cwd) / plan, run.id, units_repo=run.units_repo
        )
    except units.InitRefused as exc:
        err(str(exc))
        return 1
    except ValueError as exc:
        err(str(exc))
        return 2
    with locked_run(run.id) as saved:
        if saved is None:
            err(f"Run {run.id} has no readable record.")
            return 1
        if saved.units_repo not in (None, str(repo)):
            err(f"Run {run.id} got units in {saved.units_repo} meanwhile.")
            return 1
        saved.units_repo = str(repo)
    # A command-local AGENT_RUNS_RUN_ID is common in Codex tool shells. Bind
    # its host session here so the following owner prompt reaches the plan
    # gate even when a batched `agent-runs start` did not bind through a hook.
    session_ids = _calling_sessions(environ)
    for session_id in session_ids:
        _ = bind_session(session_id, run.id)
    _ = units.recover_initial_approval(repo, run.id, time.time())
    log_event("units-init", run=run.id, repo=str(repo), plan=found.plan)
    out(f"Run {run.id}: {len(found.units)} units from {found.plan}.")
    approval = units.load_approval(run.id)
    if approval is not None and approval.plan_sha == found.plan_sha:
        for session_id in session_ids:
            with locked_session(session_id) as session:
                session.pending_plan_sha = ""
        out("The initial plan is authorized. Spawn its skeleton unit next.")
    else:
        for session_id in session_ids:
            with locked_session(session_id) as session:
                session.pending_plan_sha = found.plan_sha
        out(f"The plan changed. The owner must reply: {units.approve_phrase(found)}")
    return 0


def cmd_units_check(environ: Mapping[str, str]) -> int:
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    lines = units.units_check(Path(run.units_repo), run.id)
    for line in lines:
        out(line)
    if not lines:
        out("units.json matches the approved plan.")
    return 1 if lines else 0


def cmd_units_restore(environ: Mapping[str, str], now: float) -> int:
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    repo = Path(run.units_repo)
    restored = units.restore_units(repo, run.id, claims.live_units(repo, run.id, now))
    if restored is None:
        err(
            f"Run {run.id}: the plan has no approval to restore from. Run "
            "agent-runs units init <plan.md>; the owner then approves it."
        )
        return 1
    out(f"Run {run.id}: units.json rewritten from the approved copy.")
    for unit in restored.units:
        out(f"  {unit.id}: {unit.status}")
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


def cmd_units_done(
    unit_id: str, cwd: str, environ: Mapping[str, str], now: float
) -> int:
    """Run a unit's approved check in ``cwd``; on exit 0 record it and mark
    the unit done. Refused before approval, while the plan is held, and
    outside the session's live claim on the unit (``_done_refusal``)."""
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    repo = Path(run.units_repo)
    state = units.plan_state(repo, run.id)
    if state.held or state.approval is None:
        err(f"Run {run.id}: {state.held or 'the plan is not approved.'}")
        return 1
    # The approved copy, never the current file, says what the check is.
    unit = next((u for u in state.approval.units.units if u.id == unit_id), None)
    if unit is None:
        err(f"Run {run.id} has no unit {unit_id}.")
        return 1
    refused = _done_refusal(repo, run.id, unit_id, cwd, _calling_sessions(environ), now)
    if refused is not None:
        err(f"Run {run.id}: {refused}")
        return 1
    try:
        code = subprocess.run(unit.check, cwd=cwd, check=False).returncode
    except OSError as exc:
        err(f"Unit {unit_id}: cannot run its check {unit.check!r}: {exc}")
        return 1
    if code != 0:
        err(f"Unit {unit_id}: its check failed with exit {code}; not done.")
        return 1
    units.record_done(run.id, unit_id, unit.check, now)
    if not units.set_status(repo, run.id, unit_id, "done"):
        err(f"Unit {unit_id}: cannot update units.json.")
        return 1
    log_event("unit-done", run=run.id, unit=unit_id, cwd=cwd)
    out(f"Unit {unit_id} is done.")
    return 0


def _consult_unblockers(run: Run, environ: Mapping[str, str]) -> set[str]:
    allowed: set[str] = set()
    consult_id = run.mode_sessions.get("consult")
    if consult_id:
        allowed.add(consult_id)
    if not _calling_sessions(environ):
        allowed.add("")
    return allowed


def cmd_units_block(
    unit_id: str, reason: str, environ: Mapping[str, str], now: float
) -> int:
    """Mark a unit blocked with a reason in the ledger."""
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    sessions = _calling_sessions(environ)
    by = sessions[0] if sessions else ""
    is_consult = bool(by) and run.mode_sessions.get("consult") == by
    before = units.block_unit(
        Path(run.units_repo),
        run.id,
        units.BlockRequest(unit_id, reason, by, now, consult=is_consult),
    )
    if before is None:
        err(f"Run {run.id} has no unit {unit_id}.")
        return 1
    out(f"Unit {unit_id} is blocked ({reason}).")
    return 0


def cmd_consult_record(
    unit_id: str,
    verdict: units.ConsultVerdict,
    note: str,
    environ: Mapping[str, str],
    now: float,
) -> int:
    """Record a consult ruling bound to the approved plan_sha."""
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    sessions = _calling_sessions(environ)
    by = sessions[0] if sessions else ""
    bound = run.mode_sessions.get("consult")
    is_owner = not sessions
    if not is_owner and (not bound or by != bound):
        who = (
            f"consult session {bound}"
            if bound
            else "the owner (no consult session bound)"
        )
        err(f"Only {who} or the owner may record a consult ruling.")
        return 1
    ok = units.record_consult(
        Path(run.units_repo),
        run.id,
        units.ConsultRuling(unit_id, verdict, by, now, note=note),
    )
    if not ok:
        err(
            f"Run {run.id}: cannot record consult for {unit_id} (unapproved or unknown)."
        )
        return 1
    out(f"Recorded consult {verdict} for unit {unit_id}.")
    return 0


def cmd_units_unblock(unit_id: str, environ: Mapping[str, str], now: float) -> int:
    """Put a blocked unit back to todo, so it can be claimed and merged again."""
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    sessions = _calling_sessions(environ)
    by = sessions[0] if sessions else ""
    repo = Path(run.units_repo)
    try:
        units.check_unblock_allowed(
            repo, run.id, unit_id, by, _consult_unblockers(run, environ)
        )
    except PermissionError as exc:
        err(str(exc))
        return 1
    before = units.unblock(repo, run.id, unit_id, by, now)
    if before is None:
        err(f"Run {run.id} has no unit {unit_id}.")
        return 1
    if before != "blocked":
        err(f"Unit {unit_id} is not blocked; it is {before}.")
        return 1
    out(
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
        err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return None
    sessions = _calling_sessions(environ)
    if not sessions:
        err(
            "Cannot tell which session is calling: neither "
            f"{' nor '.join(SESSION_ENVS)} is set. The hook claims the unit "
            "named by AGENT_RUNS_UNIT on the session's first call instead."
        )
        return None
    return run, Path(run.units_repo), sessions[0]


def cmd_claim(
    unit: str | None, cwd: str, environ: Mapping[str, str], now: float
) -> int:
    found = _worker(environ)
    if found is None:
        return 1
    run, repo, session = found
    _ = units.recover_initial_approval(repo, run.id, now)
    if run.status == "draining":
        err(f"Run {run.id} is draining. Nothing new is claimed; wind down instead.")
        return 1
    worktree = units.git_toplevel(Path(cwd))
    store = units.store_dir(repo)
    if worktree is None or store is None or units.store_dir(worktree) != store:
        err(f"{cwd} is not in a worktree of {repo}.")
        return 1
    if unit is None:
        ready = claims.next_claimable(repo, run.id, now)
        if not ready:
            err(f"Run {run.id}: no unit can be claimed now.")
            return 1
        unit = ready[0]
    base = claims.branch_base(str(worktree), run.id)
    if base is None:
        err(f"Cannot find the commit {worktree} started from.")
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
        err(str(exc))
        return 2
    if isinstance(got, str):
        err(
            claims.refusal_text(
                run.id, unit, got, claims.next_claimable(repo, run.id, now)
            )
        )
        return 1
    out(f"Unit {unit} claimed by session {session} in {worktree}.")
    return 0


def cmd_release(environ: Mapping[str, str], now: float) -> int:
    found = _worker(environ)
    if found is None:
        return 1
    run, repo, session = found
    held = claims.held_by(repo, run.id, session)
    if held is None or not claims.release(repo, run.id, held.unit, session, now):
        err(f"Session {session} holds no claim in run {run.id}.")
        return 1
    out(f"Unit {held.unit} released.")
    return 0


def cmd_need(words: Sequence[str], environ: Mapping[str, str], now: float) -> int:
    found = _worker(environ)
    if found is None:
        return 1
    run, repo, session = found
    folder = units.units_dir(repo, run.id)
    if folder is None:
        err(f"{repo} is not a git repo.")
        return 1
    held = claims.held_by(repo, run.id, session)
    text = " ".join(words)
    unit = held.unit if held is not None else None
    ledger.append(folder, "need", now, session=session, unit=unit, text=text)
    out("Noted in the ledger.")
    return 0


def cmd_spawn(
    unit: str,
    kind: str,
    resumed: bool,
    environ: Mapping[str, str],
    now: float,
    make_runner: Callable[[str], Runner],
) -> int:
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    if run.status == "draining":
        err(f"Run {run.id} is draining. No new workers are started.")
        return 1
    repo = Path(run.units_repo)
    _ = units.recover_initial_approval(repo, run.id, now)
    if resumed:
        try:
            sent = resume(repo, run.id, unit, make_runner("herdr"), now=now)
        except SpawnError as exc:
            err(str(exc))
            return 1
        for line in describe_resume(sent):
            out(line)
        return 0
    chosen = parse_kind(kind)
    if chosen is None:
        err(f"kind must be one of {', '.join(KINDS)}.")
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
        err(str(exc))
        return 1
    for line in spawn_lines(result):
        out(line)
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


def cmd_integrate(
    checks: Sequence[str] | None,
    keep_going: bool,
    environ: Mapping[str, str],
    now: float,
    *,
    base_ref: str | None = None,
) -> int:
    """Merge done units, then record the calling session as integrator."""
    run = _units_run(environ)
    if run is None:
        return 1
    if run.units_repo is None:
        err(f"Run {run.id} has no units. Run agent-runs units init <plan.md>.")
        return 1
    repo = Path(run.units_repo)
    repo_checks, bad = _repo_checks(checks)
    if bad is not None:
        return bad
    sessions = _calling_sessions(environ)
    session = sessions[0] if sessions else None
    if session is not None:
        refused = integrator_refusal(repo, run.id, run.integrator_session, session)
        if refused is not None:
            err(refused)
            return 1
    try:
        results = integrate(
            repo,
            run.id,
            repo_checks,
            keep_going=keep_going,
            now=now,
            base_ref=base_ref,
        )
    except IntegrateError as exc:
        err(str(exc))
        return 1
    return _report_integrate(run.id, session, results)


def cmd_mode(mode: str, environ: Mapping[str, str]) -> int:
    """Bind the calling session to ``mode`` in its active run."""
    run = _units_run(environ)
    sessions = _calling_sessions(environ)
    if run is None or not sessions or not bind_mode(run.id, sessions[0], mode):
        err("Need an active run and host session to bind a mode.")
        return 1
    out(f"Run {run.id}: session {sessions[0]} bound to mode `{mode}`.")
    return 0


def _find_route_ws(herdr: Runner, label: str) -> str:
    listed = herdr(["workspace", "list"])
    if listed.returncode != 0:
        return ""
    data = json.loads(listed.stdout or "{}")
    for item in data.get("result", {}).get("workspaces", ()):
        if item.get("label") == label:
            return str(item.get("workspace_id", ""))
    return ""


def _spawn_route_session(run_id: str, repo: Path, kind: str) -> int:
    """Spawn a dedicated ``route`` session in ``agent-runs:<project>``."""
    herdr = make_runner("herdr")
    label = project_workspace_label(repo.name)
    ws_id = _find_route_ws(herdr, label)
    env_args = [
        "--no-focus",
        "--env",
        f"{ENV_RUN_ID}={run_id}",
        "--env",
        "AGENT_RUNS_MODE=route",
    ]
    made = (
        herdr(
            [
                "tab",
                "create",
                "--workspace",
                ws_id,
                "--cwd",
                str(repo),
                "--label",
                "route",
                *env_args,
            ]
        )
        if ws_id
        else herdr(
            ["workspace", "create", "--cwd", str(repo), "--label", label, *env_args]
        )
    )
    if made.returncode != 0:
        err(f"Could not open route pane in herdr: {made.stderr.strip()}")
        return 1
    root_pane = json.loads(made.stdout or "{}").get("result", {}).get("root_pane", {})
    pane = str(root_pane.get("pane_id", ""))
    ws_id = str(root_pane.get("workspace_id", ws_id))
    _ = herdr(
        [
            "workspace",
            "report-metadata",
            "--source",
            "agent-runs",
            "--token",
            "managed=agent-runs",
            "--token",
            f"project={repo.name}",
            "--token",
            f"run={run_id}",
            ws_id,
        ]
    )
    _ = herdr(
        [
            "pane",
            "report-metadata",
            "--source",
            "agent-runs",
            "--title",
            "route",
            "--token",
            "managed=agent-runs",
            "--token",
            f"run={run_id}",
            "--token",
            "mode=route",
            pane,
        ]
    )
    name = agent_name(run_id, "route")
    start_cmd = ["agent", "start", name, "--kind", kind, "--pane", pane]
    if kind == "codex":
        start_cmd.extend(["--", "--no-daemon"])
    elif kind == "agy":
        start_cmd.extend(["--", "--model", "gemini-4-neon-high"])
    started = herdr(start_cmd)
    if started.returncode != 0:
        err(f"Could not start route agent {name}: {started.stderr.strip()}")
        return 1
    brief = (
        f"You are the `route` session for agent-runs run {run_id} in {repo}. "
        "Track progress with `agent-runs status`, let `agent-runs tick --wake` handle "
        "routine merges and spawns, and surface open owner decisions one at a time."
    )
    _ = herdr(["agent", "prompt", name, brief])
    out(f"Run {run_id}: started route session {name} ({kind}) in {ws_id} / {pane}.")
    return 0


@dataclass(frozen=True)
class BootstrapOpts:
    """Parameters for bootstrapping a new run with a plan and/or route session."""

    run_id: str
    plan: str
    cwd: str
    now: float
    tick: bool = False
    spawn_route: bool = False
    kind: str = "agy"


def cmd_bootstrap(opts: BootstrapOpts) -> int:
    """Bind or spawn ``route``, load ``plan``, and optionally run initial tick."""
    env = {**os.environ, ENV_RUN_ID: opts.run_id}
    if opts.plan:
        rc = cmd_units_init(opts.plan, opts.cwd, env)
        if rc != 0:
            return rc
    if opts.spawn_route:
        run = load_run(opts.run_id)
        repo = Path(run.units_repo) if run and run.units_repo else Path(opts.cwd)
        rc = _spawn_route_session(opts.run_id, units.main_checkout(repo), opts.kind)
        if rc != 0:
            return rc
    elif _calling_sessions(env):
        _ = cmd_mode("route", env)
    return (
        cmd_tick(opts.run_id, False, True, env, opts.now)
        if opts.tick and opts.plan
        else 0
    )


def _repo_checks(
    checks: Sequence[str] | None,
) -> tuple[list[list[str]] | None, int | None]:
    """The ``--check`` commands split into words, and an exit code if one is bad."""
    if checks is None:
        return None, None
    try:
        repo_checks = [shlex.split(text) for text in checks]
    except ValueError as exc:
        err(f"--check: {exc}")
        return None, 2
    if not all(repo_checks):
        err("--check needs a command.")
        return None, 2
    return repo_checks, None


def _report_integrate(
    run_id: str, session: str | None, results: Sequence[MergeResult]
) -> int:
    """Print each merge result, record the integrator, and give the exit code."""
    if not results:
        out(f"Run {run_id}: Nothing to merge.")
    for result in results:
        out(merge_line(result))
    if session is not None:
        refused = _record_integrator(run_id, session)
        if refused is not None:
            err(refused)
            return 1
    out(integrator_line(run_id, session))
    return 1 if any(r.outcome == "blocked" for r in results) else 0


def cmd_drain(
    run_id: str, grace_s: float, report: bool, now: float, *, wake: bool = False
) -> int:
    """Start a run's drain, or with ``--report`` list the holdouts."""
    if report:
        for line in fleet.drain_report(run_id, now=now, wake=wake):
            out(line)
        return 0
    try:
        result = fleet.drain(run_id, grace_s, now=now)
    except fleet.FleetError as exc:
        err(str(exc))
        return 1
    for line in fleet.drain_lines(result, run_id):
        out(line)
    return 0


def _tick_one(run: Run, now: float, opts: dispatch.TickOptions) -> None:
    assert run.units_repo is not None
    res = dispatch.tick(Path(run.units_repo), run.id, now, opts)
    if res.skipped_locked:
        out(f"Run {run.id}: tick already running; skipped.")
        return
    parts = [
        f"integrated={len(res.integrated)}",
        f"spawned={len(res.spawned)}",
        f"consult_needed={len(res.consult_needed)}",
        f"liveness_idle={res.liveness_idle}",
        f"wake_delivered={res.wake_delivered}",
    ]
    out(f"Run {run.id}: tick " + " ".join(parts))


def cmd_tick(
    run_id: str,
    dry_run: bool,
    wake: bool,
    environ: Mapping[str, str],
    now: float,
) -> int:
    """Run one deterministic T0 dispatch pass for ``run_id`` or all active runs."""
    opts = dispatch.TickOptions(
        dry_run=dry_run, wake=wake, tiers=config.load_config().tiers
    )
    target_id = run_id or _calling_run(environ) or ""
    if target_id:
        run = load_run(target_id)
        if run is None or run.units_repo is None:
            err(f"Run {target_id} has no units repo.")
            return 1
        _tick_one(run, now, opts)
        return 0
    targets = [
        r
        for r in all_runs()
        if r.status == "running" and r.draining_since is None and r.units_repo
    ]
    for target in targets:
        _tick_one(target, now, opts)
    return 0


def cmd_integrator_reset(run_id: str, environ: Mapping[str, str]) -> int:
    """Clear a run's integrator session; only from the owner's own terminal."""
    inside = [key for key in OWNER_ONLY_ENVS if environ.get(key, "").strip()]
    if inside:
        err(
            f"{', '.join(inside)} is set, so this shell belongs to an agent "
            "session or a run. Only the owner resets the integrator, from a "
            "plain terminal."
        )
        return 1
    if load_run(run_id) is None:
        err(f"No run {run_id}.")
        return 1
    with locked_run(run_id) as run:
        if run is None:
            err(f"Run {run_id} has no readable record.")
            return 1
        previous = run.integrator_session
        run.integrator_session = None
    log_event("integrator-reset", run=run_id, previous=previous, by="owner")
    out(
        f"Run {run_id}: integrator session {previous} cleared."
        if previous is not None
        else f"Run {run_id} had no integrator session."
    )
    return 0
