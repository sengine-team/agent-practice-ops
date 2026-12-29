"""The ``agent-ops`` commands for parallel runs."""

from __future__ import annotations

import os
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    claims,
    config,
    desk_cli,
    dispatch,
    dispatch_queue,
    dispatch_queue_store,
    division_pause,
    divisions,
    fleet,
    ledger,
    notice_settle,
    offload_return_collect,
    owner_direct,
    route_spawn,
    sprawl_approvals,
    token_usage,
    units,
)
from agent_ops.cli_divisions import list_briefs
from agent_ops.cli_io import err, out
from agent_ops.commands import make_runner
from agent_ops.dispatch_worktree import deliver_recovery, integrate_completed
from agent_ops.dispatch_worktree_store import RECOVERY_SCOPE
from agent_ops.integrate import (
    IntegrateError,
    integrate,
    integrator_line,
    integrator_refusal,
)
from agent_ops.integrate import describe as merge_line
from agent_ops.runs import (
    ENV_RUN_ID,
    SESSION_ENVS,
    all_runs,
    bind_mode,
    bind_session,
    calling_sessions,
    env_run_id,
    load_run,
    load_session,
    locked_run,
    locked_session,
    log_event,
)
from agent_ops.spawn import KINDS, SpawnError, describe_resume, resume, spawn
from agent_ops.spawn import describe as spawn_lines
from agent_ops.titles import run_title

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.declare import Run
    from agent_ops.dispatch_worktree import IntegrateResult
    from agent_ops.dispatch_worktree_store import RecoveryRequest
    from agent_ops.integrate import MergeResult

# Set in any agent's shell or run; `integrator reset` refuses while one is.
OWNER_ONLY_ENVS = (*SESSION_ENVS, ENV_RUN_ID, "AGENT_RUNS_UNIT")


def _calling_run(environ: Mapping[str, str]) -> str | None:
    for session_id in calling_sessions(environ):
        session = load_session(session_id)
        if session is not None and session.run_id is not None:
            return session.run_id
    return env_run_id(environ)


def _units_run(environ: Mapping[str, str], run_id: str | None = None) -> Run | None:
    run_id = run_id or _calling_run(environ)
    if run_id is None:
        err(
            "No run for this session. Bind it with agent-ops start, or "
            f"export {ENV_RUN_ID}=<run id>."
        )
        return None
    run = load_run(run_id)
    if run is None or run.status == "ended":
        err(f"Run {run_id} is missing or has ended.")
        return None
    return run


def _run_with_units(
    environ: Mapping[str, str], run_id: str | None = None
) -> tuple[Run, Path] | None:
    run = _units_run(environ, run_id)
    if run is None:
        return None
    if run.units_repo is None:
        err(f"Run {run.id} has no units. Run agent-ops units init <plan.md>.")
        return None
    return run, Path(run.units_repo)


def cmd_units_init(
    plan: str, cwd: str, environ: Mapping[str, str], *, require_scope: bool = False
) -> int:
    if (run := _units_run(environ)) is None:
        return 1
    try:
        if require_scope:
            from agent_ops import scope_publish

            scope_publish.require_before_init(run.id)
        repo, found = units.init_units(
            Path(cwd) / plan, run.id, units_repo=run.units_repo
        )
    except units.InitRefused as exc:
        err(str(exc))
        return 1
    except ValueError as exc:
        offer = ""
        if isinstance(exc, units.ApprovalUnusable):
            offer = _offer_approval(run.id, run.units_repo, Path(cwd) / plan, environ)
        err(f"{exc}{offer}")
        return 2
    with locked_run(run.id) as saved:
        if saved is None:
            err(f"Run {run.id} has no readable record.")
            return 1
        if saved.units_repo not in (None, str(repo)):
            err(f"Run {run.id} got units in {saved.units_repo} meanwhile.")
            return 1
        saved.units_repo = str(repo)
    _announce_plan(repo, found, environ, first=run.units_repo is None)
    return 0


def _offer_approval(
    run_id: str, units_repo: str | None, given: Path, environ: Mapping[str, str]
) -> str:
    """Let the owner's typed `approve` replace a damaged approval, only for the
    plan units init was given; return the line that names it."""
    found = units_repo and units.approvable_plan(Path(units_repo), run_id, given)
    _expect_approval(found.plan_sha if found else "", run_id, environ)
    if not found:
        return ""
    return f" Or, to approve {found.plan} as it is now, type `approve` in this session."


def _expect_approval(sha: str, run_id: str, environ: Mapping[str, str]) -> None:
    """Let the calling session's next `approve` confirm that plan, or none."""
    for session_id in calling_sessions(environ):
        _ = bind_session(session_id, run_id)
        with locked_session(session_id) as session:
            session.pending_plan_sha = sha


def _announce_plan(
    repo: Path, found: units.Units, environ: Mapping[str, str], *, first: bool = True
) -> None:
    # Bind here so the next prompt reaches the plan gate even without a hook.
    session_ids = calling_sessions(environ)
    for session_id in session_ids:
        _ = bind_session(session_id, found.run)
    if first:  # an earlier init stopped before it recorded the approval
        _ = units.recover_initial_approval(repo, found.run, time.time())
    log_event("units-init", run=found.run, repo=str(repo), plan=found.plan)
    out(f"Run {found.run}: {len(found.units)} units from {found.plan}.")
    state = units.plan_state(repo, found.run)
    shown = state.units.plan_sha if state.units and state.confirmable else ""
    _expect_approval(shown, found.run, environ)
    if state.held:
        out(state.held)
    else:
        out("The initial plan is authorized. Spawn its skeleton unit next.")


def cmd_units_check(environ: Mapping[str, str]) -> int:
    if (found := _run_with_units(environ)) is None:
        return 1
    run, repo = found
    lines = units.units_check(repo, run.id)
    for line in lines:
        out(line)
    if not lines:
        out("units.json matches the approved plan.")
    return 1 if lines else 0


def cmd_units_restore(environ: Mapping[str, str], now: float) -> int:
    if (found := _run_with_units(environ)) is None:
        return 1
    run, repo = found
    restored = units.restore_units(repo, run.id, claims.live_units(repo, run.id, now))
    if restored is None:
        err(
            f"Run {run.id}: the plan has no approval to restore from. Run "
            "agent-ops units init <plan.md>; the owner then approves it."
        )
        return 1
    out(f"Run {run.id}: units.json rewritten from the approved copy.")
    for unit in restored.units:
        out(f"  {unit.id}: {unit.status}")
    return 0


def _done_claim(
    active: Sequence[claims.Claim], unit_id: str, cwd: str, sessions: Sequence[str]
) -> claims.Claim | str:
    """Return the live claim for this holder and worktree, or a refusal."""
    held = next((claim for claim in active if claim.unit == unit_id), None)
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
            f"Run `agent-ops units done {unit_id}` in the claim's worktree "
            f"{held.worktree}, not in {cwd}."
        )
    return held


def _passes(
    repo: Path, unit_id: str, check: Sequence[str], cwd: str, tree: str
) -> bool:
    try:
        code = subprocess.run(
            check,
            cwd=cwd,
            check=False,
            env=sprawl_approvals.check_env(units.main_checkout(repo), Path(tree)),
        ).returncode
    except OSError as exc:
        err(f"Unit {unit_id}: cannot run its check {check!r}: {exc}")
        return False
    if code != 0:
        err(f"Unit {unit_id}: its check failed with exit {code}; not done.")
        return False
    return True


def _attempt_matches(
    claim: claims.Claim, remote: claims.Claim | None, now: float
) -> bool:
    if remote is None:
        return claim.machine == "main"
    return (
        claim == remote
        and remote.machine == "remote"
        and not claims.expired(claim, now)
    )


def _still_assigned(repo: Path, run_id: str, remote: claims.Claim | None) -> bool:
    return remote is None or (
        not claims.expired(remote, time.time())
        and claims.held_by(repo, run_id, remote.holder) == remote
    )


def cmd_units_done(
    unit_id: str,
    cwd: str,
    environ: Mapping[str, str],
    now: float,
    *,
    remote: claims.Claim | None = None,
) -> int:
    """Run a unit's approved check in ``cwd``; on exit 0 record it and mark
    the unit done. Refused before approval, while the plan is held, and
    outside the session's live claim on the unit."""
    if (found := _run_with_units(environ)) is None:
        return 1
    run, repo = found
    state = units.plan_state(repo, run.id)
    if state.held or state.approval is None:
        err(f"Run {run.id}: {state.held or 'the plan is not approved.'}")
        return 1
    # The approved copy, never the current file, says what the check is.
    unit = next((u for u in state.approval.units.units if u.id == unit_id), None)
    if unit is None:
        err(f"Run {run.id} has no unit {unit_id}.")
        return 1
    active = claims.live_claims(repo, run.id, now)
    claim = _done_claim(active, unit_id, cwd, calling_sessions(environ))
    if isinstance(claim, str):
        err(f"Run {run.id}: {claim}")
        return 1
    if not _attempt_matches(claim, remote, now):
        err("Remote results require the assigned live attempt on main.")
        return 1
    if not _passes(repo, unit_id, unit.check, cwd, claim.worktree):
        return 1
    from agent_ops import unit_scope

    if not unit_scope.ready(repo, run.id):
        err("Unit scope is not ready")
        return 1
    try:
        unit_scope.check_content(Path(claim.worktree), run.id, unit_id)
    except claims.FileScopeError as exc:
        err(str(exc))
        return 1
    if not _still_assigned(repo, run.id, remote):
        err("The remote claim changed or expired while checking.")
        return 1
    units.record_done(run.id, unit_id, unit.check, now)
    if not units.set_status(repo, run.id, unit_id, "done"):
        err(f"Unit {unit_id}: cannot update units.json.")
        return 1
    log_event("unit-done", run=run.id, unit=unit_id, cwd=cwd)
    _ = token_usage.attribute_unit(
        token_usage.UnitAttribution(
            run.id, unit_id, repo, tuple(calling_sessions(environ)), now
        )
    )
    out(f"Unit {unit_id} is done.")
    return 0


def _consult_unblockers(run: Run, environ: Mapping[str, str]) -> set[str]:
    allowed: set[str] = set()
    consult_id = run.mode_sessions.get("consult")
    if consult_id:
        allowed.add(consult_id)
    if not calling_sessions(environ):
        allowed.add("")
    return allowed


def cmd_units_block(
    unit_id: str, reason: str, environ: Mapping[str, str], now: float
) -> int:
    """Mark a unit blocked with a reason in the ledger."""
    if (found := _run_with_units(environ)) is None:
        return 1
    run, repo = found
    sessions = calling_sessions(environ)
    by = sessions[0] if sessions else ""
    is_consult = bool(by) and run.mode_sessions.get("consult") == by
    before = units.block_unit(
        repo,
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
    if (found := _run_with_units(environ)) is None:
        return 1
    run, repo = found
    sessions = calling_sessions(environ)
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
        repo,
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
    if (found := _run_with_units(environ)) is None:
        return 1
    run, repo = found
    sessions = calling_sessions(environ)
    by = sessions[0] if sessions else ""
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
        f"runs `agent-ops units done {unit_id}`; `agent-ops spawn {unit_id}` "
        "starts a new worker in the same worktree once no claim holds it."
    )
    return 0


def _worker(
    environ: Mapping[str, str], *, allow_antigravity: bool = False
) -> tuple[Run, Path, str] | None:
    sessions = calling_sessions(environ)
    conversation = (
        environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
        if allow_antigravity and not sessions
        else ""
    )
    binding = load_session(conversation) if conversation else None
    found = _run_with_units(environ, binding.run_id if binding is not None else None)
    if found is None:
        return None
    run, repo = found
    if sessions:
        return run, repo, sessions[0]
    if (
        binding is not None
        and binding.run_id == run.id
        and conversation in run.sessions
        and environ.get(ENV_RUN_ID, "").strip() in ("", run.id)
    ):
        return run, repo, conversation
    err(
        "Antigravity conversation is not bound to the calling run."
        if conversation
        else "Cannot tell which session is calling. Run this from the managed session."
    )
    return None


def cmd_claim(
    unit: str | None, cwd: str, environ: Mapping[str, str], now: float
) -> int:
    if (found := _worker(environ)) is None:
        return 1
    run, repo, session = found
    if run.status == "draining":
        err(f"Run {run.id} is draining. Nothing new is claimed; wind down instead.")
        return 1
    worktree = units.git_toplevel(Path(cwd))
    store = units.store_dir(repo)
    if worktree is None or store is None or units.store_dir(worktree) != store:
        err(f"{cwd} is not in a worktree of {repo}.")
        return 1
    assigned = (
        environ.get("AGENT_RUNS_UNIT", "").strip()
        if env_run_id(environ) == run.id
        else ""
    )
    if unit is None and assigned:
        unit = assigned
    if unit is None:
        ready = claims.next_claimable(repo, run.id, now, worktree=str(worktree))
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
            environ=environ,
        )
    except ValueError as exc:
        err(str(exc))
        return 2
    if isinstance(got, str):
        err(claims.refusal_text(run.id, unit, got))
        return 1
    out(f"Unit {unit} claimed by session {session} in {worktree}.")
    return 0


def cmd_release(environ: Mapping[str, str], now: float) -> int:
    if (found := _worker(environ)) is None:
        return 1
    run, repo, session = found
    held = claims.held_by(repo, run.id, session)
    if held is None or not claims.release(repo, run.id, held.unit, session, now):
        err(f"Session {session} holds no claim in run {run.id}.")
        return 1
    out(f"Unit {held.unit} released.")
    return 0


def cmd_need(words: Sequence[str], environ: Mapping[str, str], now: float) -> int:
    found = _worker(environ, allow_antigravity=True)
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


def perm_spec(role: str, rev: int, override: str | None) -> route_spawn.PermSpec:
    pol = config.load_config().permissions
    return route_spawn.PermSpec(
        level=override or pol.for_role(role, rev),
        role=role,
        allow_commands=pol.allow_commands,
        deny_commands=pol.deny_commands,
    )


def _spawn_permission(
    run_id: str, unit: str, override: str | None
) -> route_spawn.PermSpec:
    approval = units.load_approval(run_id)
    rows = approval.units.units if approval is not None else ()
    row = next((u for u in rows if u.id == unit), None)
    return perm_spec(
        row.mode if row is not None else "build",
        row.irreversibility if row is not None else 1,
        override,
    )


def cmd_spawn(
    unit: str,
    kind: str | None,
    resumed: bool,
    environ: Mapping[str, str],
    now: float,
    make_runner: Callable[[str], Runner],
    *,
    permissions: str | None = None,
) -> int:
    if (found := _run_with_units(environ)) is None:
        return 1
    run, repo = found
    if run.status == "draining":
        err(f"Run {run.id} is draining. No new workers are started.")
        return 1
    if resumed:
        try:
            sent = resume((repo, run.id, unit), make_runner("herdr"), now=now)
        except SpawnError as exc:
            err(str(exc))
            return 1
        for line in describe_resume(sent):
            out(line)
        return 0
    herdr_cmd = make_runner("herdr")
    perm = _spawn_permission(run.id, unit, permissions)
    picked = dispatch.unit_host(run, kind, perm.role, environ, herdr_cmd)
    if picked is None:
        err(f"kind must be one of {', '.join(KINDS)}.")
        return 2
    chosen, extra, fallback = picked
    try:
        result = spawn(
            repo,
            run.id,
            unit,
            chosen,
            herdr_cmd,
            make_runner("git"),
            now=now,
            extra_args=extra,
            allow_host_fallback=fallback,
            permissions=perm,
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
    if (found := _run_with_units(environ)) is None:
        return 1
    run, repo = found
    repo_checks, bad = _repo_checks(checks)
    if bad is not None:
        return bad
    sessions = calling_sessions(environ)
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


def cmd_reconcile_landing(
    run_id: str, evidence: tuple[str, str, str], environ: Mapping[str, str], now: float
) -> int:
    """Record evidence without assigning an integrator session."""
    run = _units_run(environ, run_id)
    if run is None:
        return 1
    try:
        if run.units_repo is None:
            raise IntegrateError(f"Run {run.id} has no approved units.")
        for session in calling_sessions(environ):
            refused = integrator_refusal(
                Path(run.units_repo), run.id, run.integrator_session, session
            )
            if refused:
                raise IntegrateError(refused)
        unit, commit, receipt_id = evidence
        matches = [b for b in list_briefs(include_resolved=True) if b.id == receipt_id]
        if len(matches) != 1:
            raise IntegrateError(f"Gate receipt {receipt_id} is missing or ambiguous.")
        out(dispatch.reconcile_landing(run, (unit, commit), matches[0], now=now))
    except (IntegrateError, OSError) as exc:
        err(str(exc))
        return 1
    return 0


def cmd_mode(mode: str, environ: Mapping[str, str]) -> int:
    """Bind the calling session to ``mode`` in its active run."""
    run = _units_run(environ)
    sessions = calling_sessions(environ)
    if run is None or not sessions or not bind_mode(run.id, sessions[0], mode):
        err("Need an active run and host session to bind a mode.")
        return 1
    out(f"Run {run.id}: session {sessions[0]} bound to mode `{mode}`.")
    return 0


def _spawn_route_session(run: Run, repo: Path, permissions: str | None) -> int:
    """Spawn the run's route session in Herdr."""
    herdr_cmd = make_runner("herdr")
    chosen, extra, fallback = dispatch.route_host(run, os.environ, herdr_cmd)
    spec = route_spawn.RouteSpec(
        run_id=run.id,
        title=run_title(run),
        goal=run.goal,
        repo=repo,
        kind=chosen,
        permissions=perm_spec("route", 1, permissions),
        extra_args=extra,
        allow_host_fallback=fallback,
    )
    res = route_spawn.spawn_route(herdr_cmd, spec)
    if res.error:
        err(res.error)
        return 1
    for line in route_spawn.format_route_lines(spec, res):
        out(line)
    if res.prompt_error:
        err(
            f"Route agent {res.name} started, but its brief was not sent: "
            f"{res.prompt_error}"
        )
    return 0


@dataclass(frozen=True)
class BootstrapOpts:
    """Parameters for bootstrapping a new run with a plan and/or route session."""

    run_id: str
    plan: tuple[Path, units.Units] | None
    cwd: str
    now: float
    tick: bool = False
    spawn_route: bool = False
    permissions: str | None = None


def cmd_bootstrap(opts: BootstrapOpts) -> int:
    """Announce the initialized plan, bind or spawn route, and optionally tick."""
    env = {**os.environ, ENV_RUN_ID: opts.run_id}
    if opts.plan:
        units.install_units(*opts.plan)
        _announce_plan(*opts.plan, {} if opts.spawn_route else env)
    if opts.spawn_route:
        if (run := load_run(opts.run_id)) is None:
            err(f"No run {opts.run_id}.")
            return 1
        repo = units.main_checkout(Path(run.units_repo or opts.cwd))
        if rc := _spawn_route_session(run, repo, opts.permissions):
            return rc
    elif calling_sessions(env):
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


def cmd_tick_schedule(now: float) -> int:
    result = dispatch.schedule_ticks(now)
    if result.returncode:
        err(f"Could not queue all tick services: {result.stderr.strip()}")
    return result.returncode


def _dispatch_notice(res: IntegrateResult) -> tuple[str, str, str] | None:
    """Report a stuck dispatch. A merge needs no action, so it sends nothing."""
    if not res.division:
        return None
    briefless = res.brief_id and not res.brief_id.startswith("b-")
    # A pass that names no commit, or the wrong one, waits until a lead acts.
    unmatched = res.detail.startswith(f"gate brief {res.brief_id} records ")
    if (
        res.outcome == "pending"
        and (briefless or unmatched)
        and "(pipeline:" not in res.detail
    ):
        key = f"dispatch-integrate:{res.dispatch_id}:pending:{res.brief_id}"
        msg = f"Dispatch {res.dispatch_id} pending on `{res.branch}` ({res.brief_id}): {res.detail}"
        return (res.division, key, msg)
    return None


def _submit_batch_recovery(request: RecoveryRequest) -> None:
    """Place the outstanding recovery request on the ordinary build queue."""
    if not request.dispatch_id:
        raise ValueError("recovery request has no reserved dispatch identity")
    entry = dispatch_queue_store.QueuedDispatch(
        id=request.key,
        queued_at=time.time(),
        repo=request.repo,
        task=(
            f"{request.goal} Diagnose the full verification failure at {request.log}. "
            "Prepare a scoped fix from current master and provide the exact commit's gate brief. "
            "Follow docs/plans/2026-12-20-plan-verification.md#v11 and preserve existing holds."
        ),
        mode="build",
        division=request.division,
        reason="failed verification batch",
        scope=RECOVERY_SCOPE,
        design_required=True,
        reserved_dispatch=request.dispatch_id,
    )
    _ = dispatch_queue_store.enqueue(entry)


def _ack_merged_notices() -> None:
    merged = {dispatch for _, dispatch in briefs.merged_dispatches()}

    def settled(dispatch_id: str, brief_id: str) -> bool:
        if dispatch_id not in merged and brief_id:
            found = briefs.find_info_brief(brief_id, None)
            return notice_settle.quiet_read_only(dispatch_id, found)
        if dispatch_id not in merged or not brief_id:
            return dispatch_id in merged
        found = briefs.find_info_brief(brief_id, None)
        return found is not None and found.is_quiet_result

    desk_cli.ack_merged(settled)


def _guarded(step: Callable[[], object]) -> bool:
    """Run one tick step; a bad state file stops that step and is reported."""
    try:
        _ = step()
    except divisions.StateReadError as exc:
        briefs.report_unreadable(exc)
        return False
    return True


def _notify_stuck(results: Sequence[IntegrateResult]) -> None:
    try:
        desk_cli.notify_outcomes([n for r in results if (n := _dispatch_notice(r))])
    except divisions.StateReadError:
        desk_cli.notify_outcomes(())  # still flushes the held pointers
        raise


def cmd_tick_dispatches() -> int:
    results: list[IntegrateResult] = []

    def recover() -> None:
        for res in results:
            if res.recovery is not None:
                deliver_recovery(res.recovery, _submit_batch_recovery)
            if res.outcome == "pending" and res.brief_id:
                out(f"Dispatch {res.dispatch_id}: {res.detail} ({res.brief_id}).")

    steps: tuple[Callable[[], object], ...] = (
        lambda: list(map(out, offload_return_collect.collect())),
        lambda: results.extend(integrate_completed()),
        recover,
        _ack_merged_notices,
        lambda: _notify_stuck(results),
        lambda: list(map(out, dispatch_queue.reconcile_preemptions())),
    )
    failed = [step for step in steps if not _guarded(step)]
    return 1 if failed else 0


def _tick_target(
    target_id: str, opts: dispatch.TickOptions, now: float, *, flush: bool
) -> int:
    run = load_run(target_id)
    if run is None or run.units_repo is None:
        err(f"Run {target_id} has no units repo.")
        return 1
    out(
        division_pause.skip_line(run, target_id)
        or dispatch.tick_summary(run, now, opts)
    )
    if flush:
        desk_cli.notify_outcomes(())
    return 0


def cmd_tick(
    run_id: str,
    dry_run: bool,
    wake: bool,
    environ: Mapping[str, str],
    now: float,
) -> int:
    cfg = config.load_config()
    pol = cfg.permissions
    opts = dispatch.TickOptions(
        dry_run=dry_run,
        wake=wake,
        tiers=cfg.tiers,
        permission_for=lambda role, rev: route_spawn.PermSpec(
            pol.for_role(role, rev), role, pol.allow_commands, pol.deny_commands
        ),
        environ=environ,
    )
    target_id = run_id or _calling_run(environ) or ""
    stale = dispatch.stale_lines(now, escalate=not dry_run and not target_id)
    if target_id:
        return _tick_target(target_id, opts, now, flush=not dry_run and wake)
    ticked, clean = 0, True
    for r in division_pause.unpaused(all_runs()):
        if r.status == "running" and r.draining_since is None and r.units_repo:
            clean &= _guarded(lambda r=r: out(dispatch.tick_summary(r, now, opts)))
            ticked += 1
    if not ticked:
        for line in stale:
            out(line)
    code = 0 if dry_run else cmd_tick_dispatches()
    return code if clean else 1


def cmd_integrator_reset(
    run_id: str, environ: Mapping[str, str], owner_said: str | None = None
) -> int:
    try:
        direction = owner_direct.direction(
            owner_said, environ, divisions.standing_desk_reason
        )
    except ValueError as exc:
        err(str(exc))
        return 1
    inside = [key for key in OWNER_ONLY_ENVS if environ.get(key, "").strip()]
    if inside and direction is None:
        err(
            f"{', '.join(inside)} is set, so this shell belongs to an agent "
            "session or a run. Only the owner resets the integrator, from a "
            f"plain terminal.{owner_direct.hint(environ, divisions.standing_desk_reason)}"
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
    by = "owner" if direction is None else direction.actor
    log_event("integrator-reset", run=run_id, previous=previous, by=by)
    if previous is not None:
        owner_direct.record(direction, "integrator reset", run_id)
    out(
        f"Run {run_id}: integrator session {previous} cleared."
        if previous is not None
        else f"Run {run_id} had no integrator session."
    )
    return 0
