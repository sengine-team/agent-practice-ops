"""The hook: bind the session to a run, apply the rules, and answer the host.

``hooks/common/hook.py`` calls ``main`` for every registered hook event, with
``AGENT_RUNS_HOOK_HOST`` naming the host. ``main`` always exits 0 and prints
nothing when it allows a call; a crash logs ``hook-error`` and allows.

A session is bound to a run by the first of these that applies:

1. it is already bound;
2. ``AGENT_RUNS_RUN_ID`` in the agent's environment;
3. its own shell call ran ``agent-runs start`` (the command itself, not a
   mention of it) and the first output line names a run created in the last
   60 s that no session has joined;
4. a pending run in the same cwd, for a brand-new session;
5. a marker that adopts a run already under way (``adopt.detect_markers``);
6. ``AGENT_RUNS_HOURS``, which declares a headless run.

Otherwise the session is undeclared. Locks are taken session first, then run.
A paused session is never bound, rebound or adopted: only the owner's prompt
or ``agent-runs resume`` lifts a pause. A session bound to a run whose record
is missing or unreadable is detached and goes on undeclared.

While a run is paused or ended, or an undeclared session is paused, the hook
counts nothing and denies every tool call except reads and writes to the
run's report. A run that is wrapping up may also ``git add`` and ``git
commit``. The owner's next prompt resumes a paused run; for an ended run it
detaches the session, which goes on undeclared.

A run with units (``agent-runs units init``) also gets the plan approval
gate and records the skeleton ack; see ``_plan_step`` and ``units``. Once the
plan is approved, a session claims the unit named by ``AGENT_RUNS_UNIT`` on
its first call, renews its claim, and stays inside its unit's modules; see
``_claim_step`` and ``claims``.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from agent_runs import claims, collide, gitrun, modules, paths
from agent_runs.adopt import DEFAULT_HOURS, HOUR, LOOP_TOOLS, detect_markers
from agent_runs.config import load_config
from agent_runs.decide import (
    Decision,
    PlanCall,
    decide,
    loop_wake,
    observe,
    plan_gate,
    record,
)
from agent_runs.declare import parse_short
from agent_runs.fleet import DRAIN_TEXT
from agent_runs.gates import git_root
from agent_runs.hosts import (
    HOSTS,
    POST_EVENTS,
    TOOL_EVENTS,
    HookInput,
    Host,
    agent_runs_command,
    allowed_while_held,
    commits,
    deny_text,
    ended_text,
    event_from,
    is_owner_prompt,
    is_read,
    names_store,
    parse,
    plan_text,
    release_command,
    render,
    render_block,
    restores,
    save_command,
    wrap_text,
    write_paths,
)
from agent_runs.integrate import INTEGRATOR_LINE, integrator_refusal
from agent_runs.notify import notify, undeclared_report
from agent_runs.progress import progress_stamp
from agent_runs.runs import (
    claim_pending,
    create_run,
    env_run_id,
    load_run,
    load_session,
    locked_run,
    locked_session,
    log_event,
    note_new_session,
    record_child,
    remember_marker,
    resolve_session,
    retire_pending,
)
from agent_runs.units import (
    plan_state,
    record_approval,
    record_skeleton_ack,
    skeleton_done,
    store_dir,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_runs.claims import Claim
    from agent_runs.decide import Event
    from agent_runs.declare import Run
    from agent_runs.modules import ModuleMap
    from agent_runs.notify import Runner
    from agent_runs.runs import SessionState
    from agent_runs.units import PlanState, Unit

type Status = Literal["running", "paused", "wrapping-up", "ended"]

HOST_ENV = "AGENT_RUNS_HOOK_HOST"
HOURS_ENV = "AGENT_RUNS_HOURS"
UNIT_ENV = "AGENT_RUNS_UNIT"
UNIT_IGNORED = ".superpowers/"  # notes a worker may keep in any unit
STAMP_SECONDS = 30.0
WRAP_BLOCKS = 2  # Stop blocks while wrapping up, before the hook lets it stop
KEEP_SECONDS = 7 * 86400.0
START_SECONDS = 60.0  # a started run binds only this soon after it was created
SWEPT_FOLDERS = ("sessions", "pending", "children", "newcomers")

# Plan 2b hooks in here: each runs at every Stop of a session bound to a run.
# They run under the session and run locks, so one that needs git queues
# that work in AFTER_LOCKS instead of running it.
ON_STOP: list[Callable[[Event, SessionState, Run], None]] = []
# Work queued during one hook call, run once its locks are released, still
# within the call's git budget. ``handle`` empties it on every call.
AFTER_LOCKS: list[Callable[[], None]] = []

_DESCRIBED = re.compile(r"Run (r-\d{8}-\d{4}-[0-9a-f]{4}):")
_INTEGRATOR = re.compile(rf"{INTEGRATOR_LINE} (r-\d{{8}}-\d{{4}}-[0-9a-f]{{4}}):")
_EXIT_LINE = re.compile(r"exit: (\d+)")
_UNSAFE_START = re.compile(r"[;&|<>`#\n\r]|\$\(")
_ANY = frozenset({"tool", "gate", "subagent", "turn-end", "result"})
# Judged on every event with an outcome, whatever its kind.
_LOOP_RULES = ("repeat-call", "ping-pong")
# The event kinds on which decide() judges each rule; a rule that was judged
# and did not fire has cleared, so its next would-pause is logged again.
_JUDGED_ON: Mapping[str, frozenset[str]] = {
    "no-progress": _ANY,
    "deadline": _ANY,
    "undeclared-idle": _ANY,
    "gate-repeat": frozenset({"gate"}),
    "gate-rate": frozenset({"gate"}),
    "no-tool-turns": frozenset({"turn-end"}),
    "agents-per-item": frozenset({"subagent"}),
    "max-agents": frozenset({"subagent"}),
    "undeclared-agents": frozenset({"subagent"}),
}


# -------------------------------------------------------------------- binding


def _is_start(command: str) -> bool:
    """Whether a shell command is itself ``agent-runs start ...``."""
    if _UNSAFE_START.search(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    return (
        len(words) >= 2 and Path(words[0]).name == "agent-runs" and words[1] == "start"
    )


def _started_run(call: HookInput, now: float) -> str | None:
    """Ruling E: the run this session's own ``agent-runs start`` just made.

    The id comes only from the first output line, ``describe()``'s ``Run
    <id>: ...``. Grok puts an ``exit: <code>`` line before the output; it is
    skipped when the code is 0 and refuses the bind otherwise. The run must be live, made in the last 60 s, with no
    session yet, so a command that merely mentions ``agent-runs start`` or
    prints another run's id binds nothing.
    """
    if call.name != "PostToolUse" or not call.is_shell:
        return None
    if not _is_start(call.command):
        return None
    lines = call.output.splitlines()
    if lines:
        leading = _EXIT_LINE.fullmatch(lines[0])
        if leading is not None:
            if int(leading.group(1)) != 0:
                return None
            lines = lines[1:]
    match = _DESCRIBED.match(lines[0]) if lines else None
    if match is None:
        return None
    run = load_run(match.group(1))
    if run is None or run.status == "ended" or run.sessions:
        return None
    if not 0.0 <= now - run.created <= START_SECONDS:
        return None
    return run.id


def _known_run(run_id: str, session_id: str) -> str | None:
    """The id when the run exists and has not ended; a session never joins an
    ended run, so one detached by the owner stays detached."""
    if not (paths.run_dir(run_id) / "run.json").is_file():
        log_event("unknown-run", session=session_id, run=run_id)
        return None
    with locked_run(run_id) as run:  # session lock first, then run: allowed
        usable = run is not None and run.status != "ended"
    return run_id if usable else None


def _bind(session: SessionState, run_id: str) -> None:
    session.run_id = run_id
    session.wrap_blocks = 0
    session.held_unit = ""  # a claim belongs to one run
    session.out_of_scope = []


def _headless(environ: Mapping[str, str], now: float) -> Run | None:
    hours = environ.get(HOURS_ENV, "").strip()
    if not hours:
        return None
    try:
        run = parse_short(f"{hours}h headless run", now)
    except ValueError as exc:
        log_event("env-error", key=HOURS_ENV, error=str(exc))
        return None
    run.source = "env"
    return run


def _pick_run(
    call: HookInput, session_id: str, environ: Mapping[str, str], now: float
) -> str | None:
    """Binding steps 2, 3, 5 and 6 for a session that has no run and no pause."""
    started = _started_run(call, now)
    for found in (env_run_id(environ), started):
        if found is not None:
            known = _known_run(found, session_id)
            if known is not None:
                if found == started:
                    retire_pending(known)
                return known
    tool = call.tool if call.name == "PreToolUse" else None
    run = detect_markers(call.cwd, session_id, call.host, tool, now=now)
    if run is None:
        run = _headless(environ, now)
    if run is None:
        return None
    create_run(run)
    remember_marker(run.marker, run.id)
    log_event("adopt", run=run.id, session=session_id, source=run.source)
    return run.id


def _rebind_on_start(
    call: HookInput, session: SessionState, session_id: str, now: float
) -> None:
    """Ruling E wins over an earlier binding: the session's own ``agent-runs
    start`` names the run it works for, even if a marker adopted it a moment
    before, on that same call's PreToolUse. A paused session is not rebound."""
    if session.paused_reason is not None:
        return
    old = session.run_id
    if old is None:
        return
    started = _started_run(call, now)
    if started is None or started == old:
        return
    with locked_run(old) as previous:
        if previous is not None and previous.status == "paused":
            return
        if previous is not None:
            previous.sessions = [s for s in previous.sessions if s != session_id]
    _bind(session, started)
    retire_pending(started)
    log_event("rebind", session=session_id, run=started, previous=old)


# ------------------------------------------------------------------ the step


def _status(session: SessionState, run: Run | None) -> Status:
    if run is None:
        return "paused" if session.paused_reason is not None else "running"
    if run.status == "paused":
        return "paused"
    if run.status == "wrapping-up":
        return "wrapping-up"
    if run.status == "ended":
        return "ended"
    return "running"


def _progress(
    call: HookInput, session: SessionState, run: Run | None, now: float
) -> None:
    """Run ``progress_stamp`` after real work, at most every 30 s, and keep it.

    Real work is a finished shell or write call, or a Stop. The stamp is kept
    in the session, so the next observed event sees a change even when this
    call counts as nothing. The first stamp after a session joins a run is
    its baseline, not progress.
    """
    if run is None:
        return
    baseline = session.stamp_checked is None
    worked = call.name == "Stop" or (
        call.name in POST_EVENTS and (call.is_shell or bool(write_paths(call)))
    )
    last = session.stamp_checked or 0.0
    if not baseline and (not worked or now - last < STAMP_SECONDS):
        return
    root = git_root(call.cwd)
    if root and root not in run.repos:
        run.repos.append(root)
    session.stamp_checked = now
    session.stamp_latest, session.stamp_fingerprint = progress_stamp(run, run.repos)
    if baseline:
        session.progress_fingerprint = session.stamp_fingerprint


def _log_would(
    decision: Decision,
    event: Event,
    session: SessionState,
    session_id: str,
    run: Run | None,
) -> None:
    """Log each observed rule once, and again only after it has cleared."""
    fired = set(decision.would)
    for rule in decision.would:
        if rule not in session.would_logged:
            log_event(
                "would-pause",
                rule=rule,
                run=run.id if run is not None else None,
                session=session_id,
                reason=decision.reason,
            )
    judged = {rule for rule, kinds in _JUDGED_ON.items() if event.kind in kinds}
    if event.outcome:
        judged.update(_LOOP_RULES)
    if event.full_read:
        judged.add("reread")
    kept = [r for r in session.would_logged if r in fired or r not in judged]
    session.would_logged = kept + [r for r in decision.would if r not in kept]


def _note_turn(call: HookInput, session: SessionState, session_id: str) -> None:
    """Track turns. A Codex goal continuation is a new turn with no prompt,
    and counts as the owner's turn for the no-tool-turns rule."""
    if call.agent_id or not call.turn:
        return
    if call.name == "UserPromptSubmit":
        session.turn_id = call.turn
    elif call.host == "codex" and call.name in TOOL_EVENTS:
        if session.turn_id and call.turn != session.turn_id:
            log_event("goal-continuation", session=session_id, turn=call.turn)
            session.system_turn = False
        session.turn_id = call.turn


def _is_wake(call: HookInput, session: SessionState) -> bool:
    """A loop wake: a loop tool call, or a ``/loop`` or cron prompt."""
    if call.agent_id or call.subagent:
        return False
    if call.name == "PreToolUse":
        return call.tool in LOOP_TOOLS
    if call.name != "UserPromptSubmit" or call.prompt is None:
        return False
    text = call.prompt.strip()
    return text.startswith("/loop") or text in {
        cron.strip() for cron in session.cron_prompts
    }


def _reply(
    call: HookInput,
    event: Event | None,
    session: SessionState,
    run: Run | None,
    session_id: str,
    decision: Decision | None,
) -> str:
    status = _status(session, run)
    if status == "running":
        return ""
    ident = run.id if run is not None else session_id
    report = run.report if run is not None else undeclared_report(session_id)
    if status == "paused":
        reason = session.paused_reason or "The run is paused."
        if decision is not None and decision.action == "pause":
            reason = decision.reason
        text = deny_text(ident, reason, report)
    elif status == "wrapping-up":
        reason = "The deadline has passed."
        if decision is not None and decision.action == "wrap-up":
            reason = decision.reason
        text = wrap_text(ident, reason, report)
    else:
        text = ended_text(ident, report)
    if call.name == "PreToolUse":
        if allowed_while_held(call, [report]):
            return ""
        if status == "wrapping-up" and call.is_shell and save_command(call.command):
            return ""  # the last work may still be committed
        return render(call.host, Decision("pause", reason=text), "PreToolUse")
    if event is None or event.kind != "turn-end":
        return ""
    if status == "wrapping-up":
        if Path(report).is_file():
            return ""
        if call.stop_hook_active or session.wrap_blocks >= WRAP_BLOCKS:
            return render(call.host, Decision("end", reason=text), "Stop")
        session.wrap_blocks += 1
        return render(call.host, Decision("wrap-up", reason=text), "Stop")
    if (
        status == "paused"
        and call.host != "grok"
        and not call.stop_hook_active
        and not session.pause_blocked
        and _empty_report(report)
    ):
        session.pause_blocked = True  # one block per pause, then it stops
        return render_block(call.host, text)
    return render(call.host, Decision("pause", reason=text), "Stop")


def _empty_report(report: str) -> bool:
    try:
        return Path(report).stat().st_size == 0
    except OSError:
        return True


def _on_stop(event: Event | None, session: SessionState, run: Run | None) -> None:
    if event is None or event.kind != "turn-end" or run is None:
        return
    for callback in ON_STOP:
        callback(event, session, run)


def _collisions_on_stop(event: Event, _session: SessionState, run: Run) -> None:
    """Queue the Stop collision check of a worker's branch (``collide``)."""
    if run.units_repo is None or run.status == "ended":
        return
    AFTER_LOCKS.append(
        partial(
            collide.worker_stop,
            Path(run.units_repo),
            run.id,
            event.session_id,
            event.now,
        )
    )


ON_STOP.append(_collisions_on_stop)


def _after_locks() -> None:
    """Run the queued work. A failure is logged, never lost with the reply."""
    while AFTER_LOCKS:
        work = AFTER_LOCKS.pop(0)
        try:
            work()
        except Exception as exc:
            # Queued checks only inform; the call's answer must still go out.
            log_event("after-locks-error", type=type(exc).__name__, message=str(exc))


def _step(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run | None,
    now: float,
    runner: Runner | None,
    environ: Mapping[str, str],
    fetched: _Fetched,
) -> str:
    mine = _renew(session_id, run, now)
    if run is not None:
        _record_integrator(session_id, run, fetched)
    reply = _rules_step(call, session_id, session, run, now, runner)
    if reply:
        return reply
    if run is None or run.units_repo is None or run.status == "ended":
        return ""
    if run.status == "draining":
        drained = _drain_reply(call, session, run, mine)
        if drained is not None:
            return drained
    state = plan_state(Path(run.units_repo), run.id)
    reply = _plan_step(call, session_id, session, run, now, state)
    if reply:
        return reply
    return _claim_step(
        call, session_id, session, run, now, state, environ, fetched, mine
    )


def _rules_step(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run | None,
    now: float,
    runner: Runner | None,
) -> str:
    if call.name == "Stop" and call.cron_prompts is not None and not call.agent_id:
        session.cron_prompts = list(call.cron_prompts)
    _note_turn(call, session, session_id)
    if run is not None and run.status != "paused":
        session.paused_reason = None  # resumed elsewhere, e.g. agent-runs resume
    event = event_from(
        call, now, cron_prompts=session.cron_prompts, session_id=session_id
    )
    status = _status(session, run)
    if status != "paused":
        session.pause_blocked = False
    owner = event is not None and event.kind == "owner-prompt"
    if call.name == "UserPromptSubmit" and not (call.agent_id or call.subagent):
        session.system_turn = not owner  # observe() clears it for the owner
    if owner and status == "paused":
        log_event("resume", run=run.id if run is not None else None, session=session_id)
        status = "running"  # observe() clears the pause
        session.pause_blocked = False
    if run is not None and status == "ended" and owner:
        log_event("detach", run=run.id, session=session_id)
        run.sessions = [s for s in run.sessions if s != session_id]
        session.run_id = None
        return ""
    if status in ("paused", "ended"):
        _on_stop(event, session, run)
        return _reply(call, event, session, run, session_id, None)
    _progress(call, session, run, now)
    if _is_wake(call, session):
        loop_wake(session, now)
    if event is None:
        return _reply(call, event, session, run, session_id, None)
    if run is not None and run.source == "loop" and call.tool in LOOP_TOOLS:
        run.deadline = max(run.deadline, now + DEFAULT_HOURS * HOUR)
    progress = (session.stamp_latest, session.stamp_fingerprint)
    cfg = load_config()
    observe(event, session, run, progress, cfg)
    decision = decide(event, session, run, progress, cfg)
    record(decision, session, run)
    _log_would(decision, event, session, session_id, run)
    if decision.action == "pause":
        notify(run, decision.reason, session_id=session_id, runner=runner)
    _on_stop(event, session, run)
    return _reply(call, event, session, run, session_id, decision)


# ----------------------------------------------------------------- draining


def _drain_reply(
    call: HookInput, session: SessionState, run: Run, mine: Claim | None
) -> str | None:
    """A worker's answer while the run drains; None for any other session.

    A worker is a session that holds a claim or last held one. It may read,
    write its report, run ``agent-runs release`` and ``git add``/``git
    commit`` in its own worktree (past the plan gate's commit rule); all
    else is denied with ``DRAIN_TEXT``. After its release it may only read
    and write its report, and is told to stop.
    """
    if mine is None and not session.held_unit:
        return None
    if mine is not None:
        session.held_unit = mine.unit
    if call.name != "PreToolUse":
        return ""
    if allowed_while_held(call, [run.report]):
        return ""
    if mine is None:
        return _deny(
            call,
            f"Run {run.id} is draining and this session no longer holds unit "
            f"{session.held_unit}. Write what you finished to {run.report} if "
            "you have not, then stop.",
        )
    if call.is_shell:
        if release_command(call.command):
            return ""
        tree = Path(mine.worktree).resolve()
        here = Path(call.cwd).resolve()
        if save_command(call.command) and here.is_relative_to(tree):
            return ""
    return _deny(call, DRAIN_TEXT)


# ------------------------------------------------------------ plan approval


def _repo_relative(path: str, cwd: str) -> str:
    """A written path relative to its repo root, symlinks resolved; empty
    when it is in no repo."""
    target = (Path(cwd) / path).resolve()
    root = git_root(str(target.parent))
    if not root:
        return ""
    try:
        return target.relative_to(root).as_posix()
    except ValueError:
        return ""


def _stores(repo: Path) -> tuple[Path, ...]:
    """The folders only agent-runs writes: its state folder, and the units
    folder in the repo's git common dir."""
    found = [paths.state_dir().resolve()]
    store = store_dir(repo)
    if store is not None:
        found.append(store)
    return tuple(found)


def _inside(path: str, cwd: str, stores: Sequence[Path]) -> bool:
    target = (Path(cwd) / path).resolve()
    return any(target.is_relative_to(store) for store in stores)


def _owner_plan_prompt(call: HookInput, state: PlanState, run: Run, now: float) -> None:
    """Record the owner's approval, or their first prompt after the skeleton."""
    repo = Path(run.units_repo or "")
    if record_approval(repo, run.id, call.prompt or "", now):
        return
    approval = state.approval
    if (
        not state.held
        and state.units is not None
        and approval is not None
        and approval.skeleton_ack is None
        and skeleton_done(state.units, state.done)
    ):
        _ = record_skeleton_ack(run.id, now)


def _plan_step(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run,
    now: float,
    state: PlanState,
) -> str:
    """The approval gate and the skeleton ack, in a run with units (plan 2b).

    Every call compares the plan and ``units.json`` with the approval; a
    changed plan clears it. A PreToolUse write outside ``docs/`` and
    ``.superpowers/``, or a ``git commit``, is denied until the plan holds.
    Other shell commands are not inspected before approval (ruling R13),
    except that no tool call may write the agent-runs stores, at any time.
    """
    if run.units_repo is None:
        return ""
    if call.name == "UserPromptSubmit":
        if is_owner_prompt(call.host, call, session.cron_prompts):
            _owner_plan_prompt(call, state, run, now)
        return ""
    if call.name != "PreToolUse":
        return ""
    report = os.path.normpath(run.report)
    written = [
        path
        for path in write_paths(call)
        if os.path.normpath(Path(call.cwd) / path) != report
    ]
    stores = _stores(Path(run.units_repo))
    targets = tuple(_repo_relative(path, call.cwd) for path in written)
    commit = call.is_shell and commits(call.command)
    store = any(_inside(path, call.cwd, stores) for path in written) or (
        call.is_shell
        and names_store(call.command, [str(s) for s in stores], run.report, call.cwd)
    )
    decision = plan_gate(PlanCall(state.held, targets, commit, store))
    if decision.action == "allow":
        return ""
    log_event("plan-gate", run=run.id, session=session_id, tool=call.tool)
    text = plan_text(run.id, decision.reason)
    return render(call.host, Decision("deny", reason=text), "PreToolUse")


# ------------------------------------------------------- claims and scope


@dataclass(frozen=True)
class _Fetched:
    """Git answers gathered before the session and run locks are taken, so
    no git subprocess runs while a lock every session shares is held.

    ``claim`` is the session's claim as read then. ``wanted`` says the call
    needed its worktree's changes since the claim's base, and ``changed``
    holds them, or None when git failed. ``snapshot`` is the session's
    ``out_of_scope`` as read then: under the lock, ``changed`` replaces it
    only if no other call of the session changed it meanwhile. ``tree``,
    ``branch`` and ``base`` describe the worktree for a first claim of
    ``AGENT_RUNS_UNIT``.
    """

    claim: Claim | None = None
    wanted: bool = False
    changed: list[str] | None = None
    snapshot: tuple[str, ...] = ()
    tree: str = ""
    branch: str = ""
    base: str | None = None
    integrator_of: str = ""  # a run this session may now be integrator of


def _units_run(run_id: str | None) -> Run | None:
    run = load_run(run_id) if run_id is not None else None
    if run is None or run.units_repo is None or run.status == "ended":
        return None
    return run


def _is_integrate(command: str) -> bool:
    """Whether a shell command is itself ``agent-runs integrate ...``."""
    if _UNSAFE_START.search(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    return (
        len(words) >= 2
        and Path(words[0]).name == "agent-runs"
        and words[1] == "integrate"
    )


def _integrator_of(call: HookInput, session_id: str) -> str:
    """R12 for hosts with no session variable, such as Grok: the run whose
    integrator this session became by running ``agent-runs integrate``.

    The command must be the call's whole shell command, its output must
    carry the ``Integrator for run <id>:`` line, the session must be bound
    to that run, and ``integrator_refusal`` must allow it. Empty otherwise.
    Unlocked; the caller sets the field under the run lock.
    """
    if call.name not in POST_EVENTS or not call.is_shell:
        return ""
    if not _is_integrate(call.command):
        return ""
    found = next(
        (m for m in map(_INTEGRATOR.match, call.output.splitlines()) if m), None
    )
    if found is None:
        return ""
    saved = load_session(session_id)
    run = _units_run(found.group(1))
    if saved is None or run is None or run.units_repo is None:
        return ""
    if saved.run_id != run.id or run.integrator_session == session_id:
        return ""
    refused = integrator_refusal(
        Path(run.units_repo), run.id, run.integrator_session, session_id
    )
    if refused is not None:
        log_event("integrator-refused", run=run.id, session=session_id, why=refused)
        return ""
    return run.id


def _prefetch(call: HookInput, session_id: str, environ: Mapping[str, str]) -> _Fetched:
    """Run the call's git work, unlocked and within the call's git budget."""
    found = _prefetch_claim(call, session_id, environ)
    integrator = _integrator_of(call, session_id)
    return replace(found, integrator_of=integrator) if integrator else found


def _record_integrator(session_id: str, run: Run, fetched: _Fetched) -> None:
    """Under the run lock: record the session ``_integrator_of`` allowed,
    unless another session became integrator meanwhile."""
    if fetched.integrator_of != run.id:
        return
    if run.integrator_session not in (None, session_id):
        log_event(
            "integrator-refused",
            run=run.id,
            session=session_id,
            why=f"session {run.integrator_session} is the integrator",
        )
        return
    if run.integrator_session is None:
        run.integrator_session = session_id
        log_event("integrator", run=run.id, session=session_id, previous=None)


def _prefetch_claim(
    call: HookInput, session_id: str, environ: Mapping[str, str]
) -> _Fetched:
    """The claim's git answers for this call."""
    saved = load_session(session_id)
    run_id = saved.run_id if saved is not None else None
    run = _units_run(run_id or env_run_id(environ))
    if run is None or run.units_repo is None:
        return _Fetched()
    repo = Path(run.units_repo)
    mine = claims.held_by(repo, run.id, session_id)
    if mine is not None:
        pending = saved is not None and bool(saved.out_of_scope)
        wanted = (call.name in POST_EVENTS and call.is_shell) or (
            call.name == "PreToolUse" and pending
        )
        if not wanted:
            return _Fetched(claim=mine)
        return _Fetched(
            wanted=True,
            snapshot=tuple(saved.out_of_scope) if saved is not None else (),
            claim=mine,
            changed=claims.changed_paths(mine.worktree, mine.base),
        )
    unit = environ.get(UNIT_ENV, "").strip()
    if not unit or env_run_id(environ) != run.id:
        return _Fetched()
    if saved is not None and saved.held_unit:
        return _Fetched()
    tree = git_root(call.cwd)
    if not tree or not _same_repo(Path(tree), repo):
        return _Fetched()
    return _Fetched(
        tree=tree,
        branch=claims.current_branch(tree),
        base=claims.branch_base(tree, run.id),
    )


def _renew(session_id: str, run: Run | None, now: float) -> Claim | None:
    """The session's claim, renewed when due. Runs on every hook call, before
    any rule or the plan gate can answer it, so a pause or a held plan never
    lets a working session's claim expire."""
    if run is None or run.units_repo is None or run.status == "ended":
        return None
    repo = Path(run.units_repo)
    mine = claims.held_by(repo, run.id, session_id)
    if mine is not None and claims.renew_due(mine, now):
        _ = claims.renew(repo, run.id, mine.unit, session_id, now)
    return mine


def _deny(call: HookInput, text: str) -> str:
    return render(call.host, Decision("deny", reason=text), "PreToolUse")


def _common_dir(root: Path) -> Path | None:
    """The git common dir of a worktree, read from its ``.git`` entry with no
    subprocess: a folder for the main checkout, or a ``gitdir:`` file whose
    folder names the common dir in ``commondir``."""
    dot_git = root / ".git"
    if dot_git.is_dir():
        return dot_git.resolve()
    try:
        line = dot_git.read_text().strip()
    except OSError:
        return None
    if not line.startswith("gitdir:"):
        return None
    gitdir = (root / line.removeprefix("gitdir:").strip()).resolve()
    try:
        common = (gitdir / "commondir").read_text().strip()
    except FileNotFoundError:
        return gitdir
    except OSError:
        return None
    return (gitdir / common).resolve()


def _same_repo(target: Path, repo: Path) -> bool:
    """Whether a path is in some worktree of ``repo``. Starts no git
    subprocess, so it is safe under the locks."""
    root = git_root(str(target))
    store = store_dir(repo)  # cached by _prefetch
    if not root or store is None:
        return False
    return _common_dir(Path(root)) == store.parent


def _first_claim(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run,
    now: float,
    environ: Mapping[str, str],
    fetched: _Fetched,
) -> tuple[Claim | None, str]:
    """Claim ``AGENT_RUNS_UNIT`` for a session that never held a claim
    (ruling R7). Returns the claim, or the deny for a refused claim.

    A refused claim denies each PreToolUse except reads and ``agent-runs``
    commands, so the worker can claim another unit.
    """
    unit = environ.get(UNIT_ENV, "").strip()
    repo = Path(run.units_repo or "")
    if (
        run.status == "draining"
        or session.held_unit
        or not unit
        or env_run_id(environ) != run.id
    ):
        return None, ""
    if not fetched.tree or fetched.base is None:
        return None, ""
    try:
        got = claims.claim(
            repo,
            run.id,
            unit,
            session_id,
            fetched.tree,
            fetched.branch,
            now,
            base=fetched.base,
        )
    except ValueError:
        got = "unknown"  # not a unit id at all
    if not isinstance(got, str):
        return got, ""
    log_event("claim-refused", run=run.id, session=session_id, unit=unit, reason=got)
    if call.name != "PreToolUse" or is_read(call):
        return None, ""
    if call.is_shell and agent_runs_command(call.command):
        return None, ""
    nexts = [u for u in claims.next_claimable(repo, run.id, now) if u != unit]
    return None, _deny(call, claims.refusal_text(run.id, unit, got, nexts))


def _lost_reply(
    call: HookInput, session_id: str, session: SessionState, run: Run
) -> str:
    """A session whose claim is gone may only read, restore files, write its
    report, or run ``agent-runs``: it is no longer in a claimed unit."""
    if call.name != "PreToolUse" or allowed_while_held(call, [run.report]):
        return ""
    if call.is_shell and (agent_runs_command(call.command) or restores(call.command)):
        return ""
    unit = session.held_unit
    holder = claims.holder_of(Path(run.units_repo or ""), run.id, unit)
    how = (
        f"its claim expired and session {holder} took it over"
        if holder and holder != session_id
        else "its claim was released"
    )
    return _deny(
        call,
        f"Run {run.id}: this session no longer holds unit {unit}: {how}. Claim "
        "a unit again with `agent-runs claim [unit]`, or write what you "
        f"finished to {run.report} and stop.",
    )


def _scope_text(unit: Unit) -> str:
    return (
        f"Outside unit {unit.id} (modules: {', '.join(unit.modules)}). Note what "
        "you need in the ledger with `agent-runs need`, or ask the integrator."
    )


class _Scope:
    """What one hook call needs to judge paths for a claimed unit. The
    module map is read at most once per call."""

    def __init__(
        self, run: Run, session_id: str, mine: Claim, unit: Unit, shared: list[str]
    ) -> None:
        self.run: Run = run
        self.session_id: str = session_id
        self.mine: Claim = mine
        self.unit: Unit = unit
        self.shared: list[str] = shared
        self.tree: Path = Path(mine.worktree).resolve()
        self._map: ModuleMap | None = None

    def modules(self) -> ModuleMap:
        if self._map is None:
            self._map = modules.load_modules(Path(self.run.units_repo or ""))
            if not self._map.available:
                log_event(
                    "scope-unavailable",
                    run=self.run.id,
                    session=self.session_id,
                    reason=self._map.reason,
                )
        return self._map

    def ignored(self, rel: str) -> bool:
        if rel.startswith(UNIT_IGNORED):
            return True
        return (self.tree / rel).resolve() == Path(self.run.report).resolve()

    def allowed(self, rel: str) -> bool:
        integrator = self.session_id == self.run.integrator_session
        found = self.modules()
        if not found.available:  # hooks never fail closed (ruling R2)
            return integrator or not claims.integrator_path(rel, self.shared)
        return claims.in_scope(rel, self.unit, found, self.shared, integrator)

    def outside(self, changed: Sequence[str] | None) -> list[str] | None:
        """The changed paths outside the unit; None when there is no fresh
        answer, so the caller keeps what it knew before."""
        if changed is None:
            return None
        return [
            rel for rel in changed if not self.ignored(rel) and not self.allowed(rel)
        ]

    def dirty_text(self, found: Sequence[str]) -> str:
        return (
            f"Unit {self.unit.id} changed paths outside its modules "
            f"({', '.join(self.unit.modules)}): {', '.join(found)}. Restore each "
            f"one before going on: `git checkout {self.mine.base} -- <path>` for "
            "a file that existed when the branch started, and delete a file "
            "that is new (`git rm -f <path>` or `rm <path>`). Note what you "
            "need in the ledger with `agent-runs need`, or ask the integrator."
        )


def _written(call: HookInput, report: str) -> list[Path]:
    targets = [(Path(call.cwd) / path).resolve() for path in write_paths(call)]
    report_path = Path(report).resolve() if report else None
    return [target for target in targets if target != report_path]


def _scope_reply(
    call: HookInput, session: SessionState, scope: _Scope, changed: list[str] | None
) -> str:
    """PreToolUse in a claimed worktree: deny while a shell call left paths
    outside the unit, and deny a write outside it."""
    if session.out_of_scope:
        found = scope.outside(changed)
        if found is not None:
            session.out_of_scope = found
        settles = is_read(call) or (
            call.is_shell
            and (restores(call.command) or agent_runs_command(call.command))
        )
        if session.out_of_scope and not settles:
            return _deny(call, scope.dirty_text(session.out_of_scope))
    repo = Path(scope.run.units_repo or "")
    for target in _written(call, scope.run.report):
        if not target.is_relative_to(scope.tree):
            if _same_repo(target, repo):
                return _deny(call, _scope_text(scope.unit))
            continue
        rel = target.relative_to(scope.tree).as_posix()
        if not scope.ignored(rel) and not scope.allowed(rel):
            return _deny(call, _scope_text(scope.unit))
    return ""


def _shared_reply(
    call: HookInput, session_id: str, run: Run, shared: Sequence[str], now: float
) -> str:
    """A session with no claim may not write in a worktree another session
    holds a live claim on, and only the integrator writes the integrator's
    paths, in any worktree of the repo. The integrator itself is exempt."""
    if call.name != "PreToolUse" or session_id == run.integrator_session:
        return ""
    targets = _written(call, run.report)
    if not targets:
        return ""
    repo = Path(run.units_repo or "")
    held = claims.live_claims(repo, run.id, now)
    for target in targets:
        owner = next(
            (c for c in held if target.is_relative_to(Path(c.worktree).resolve())),
            None,
        )
        if owner is not None:
            return _deny(
                call,
                f"{target} is in the worktree of unit {owner.unit}, which session "
                f"{owner.holder} holds. Only that session writes there.",
            )
        root = git_root(str(target))
        if not root or not _same_repo(target, repo):
            continue
        rel = target.relative_to(Path(root).resolve()).as_posix()
        if claims.integrator_path(rel, shared):
            return _deny(
                call,
                f"{rel} belongs to the integrator of run {run.id}. Note what you "
                "need in the ledger with `agent-runs need`, or ask the integrator.",
            )
    return ""


def _claim_step(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run,
    now: float,
    state: PlanState,
    environ: Mapping[str, str],
    fetched: _Fetched,
    mine: Claim | None,
) -> str:
    """Claims and the scope gate, once the plan is approved.

    Always enforced in a run with units (ruling R6). ``mine`` is the
    session's claim, already renewed by ``_renew``. After a shell call the
    claim's worktree is compared with its base, and paths changed outside
    the unit deny the next call until they are restored. A session whose
    claim is gone is denied all but reads, restores and ``agent-runs``.
    """
    approval = state.approval
    if state.held or approval is None or run.units_repo is None:
        return ""
    shared = approval.units.integrator_paths
    if mine is None:
        if session.held_unit:
            return _lost_reply(call, session_id, session, run)
        mine, reply = _first_claim(
            call, session_id, session, run, now, environ, fetched
        )
        if reply:
            return reply
    if mine is None:
        return _shared_reply(call, session_id, run, shared, now)
    session.held_unit = mine.unit
    unit = next((u for u in approval.units.units if u.id == mine.unit), None)
    if unit is None:
        return ""
    scope = _Scope(run, session_id, mine, unit, shared)
    seen = fetched.claim
    same = seen is not None and (seen.unit, seen.worktree, seen.base) == (
        mine.unit,
        mine.worktree,
        mine.base,
    )
    if same and fetched.wanted and fetched.changed is None:
        log_event("scope-git-failed", run=run.id, worktree=mine.worktree)
    # A newer call of this session may have changed out_of_scope since the
    # prefetch; then its answer wins over this stale one.
    fresh = same and fetched.snapshot == tuple(session.out_of_scope)
    changed = fetched.changed if fresh else None
    if call.name in POST_EVENTS and call.is_shell:
        found = scope.outside(changed)
        if found is not None:
            session.out_of_scope = found
        if found:
            log_event(
                "out-of-scope",
                run=run.id,
                session=session_id,
                unit=unit.id,
                paths=found,
            )
        return ""
    if call.name != "PreToolUse":
        return ""
    return _scope_reply(call, session, scope, changed)


# ------------------------------------------------------------------ the hook


def _sweep() -> None:
    """Delete session, pending, child and lock files untouched for 7 days."""
    root = paths.state_dir()
    now = time.time()  # file times are wall-clock, whatever the event says
    for folder in SWEPT_FOLDERS:
        try:
            entries = list(os.scandir(root / folder))
        except FileNotFoundError:
            continue
        for entry in entries:
            try:
                if entry.is_file() and now - entry.stat().st_mtime > KEEP_SECONDS:
                    Path(entry.path).unlink(missing_ok=True)
            except FileNotFoundError:
                continue  # another hook removed it first


def handle(
    host: Host,
    event_name: str,
    payload: Mapping[str, object],
    *,
    environ: Mapping[str, str],
    now: float,
    runner: Runner | None = None,
) -> str:
    """Answer one hook call; the reply is empty when the call is allowed."""
    call = parse(host, payload, event_name)
    if call.name == "SessionStart":
        _sweep()
        note_new_session(call.session_id, call.cwd, now)
        return ""
    if call.name == "SubagentStart":
        if host == "grok" and call.child_session:
            record_child(call.child_session, resolve_session(call.session_id))
        return ""
    session_id = resolve_session(call.session_id)
    AFTER_LOCKS.clear()  # nothing carries over from an earlier call
    with gitrun.budget():
        try:
            return _locked_step(call, session_id, environ, now, runner)
        finally:
            _after_locks()


def _locked_step(
    call: HookInput,
    session_id: str,
    environ: Mapping[str, str],
    now: float,
    runner: Runner | None,
) -> str:
    """Bind the session and run the step, under the session then run locks.
    Git work runs first, unlocked (``_prefetch``)."""
    started = _started_run(call, now)  # a run only this session may join
    if not paths.session_file(session_id).exists():
        note_new_session(session_id, call.cwd, now)
        if env_run_id(environ) is None and started is None:
            _ = claim_pending(session_id, call.cwd, now)  # binds it when it claims
    fetched = _prefetch(call, session_id, environ)
    with locked_session(session_id) as session:
        _rebind_on_start(call, session, session_id, now)
        run_id = session.run_id
        if run_id is None and session.paused_reason is None:
            run_id = _pick_run(call, session_id, environ, now)
            if run_id is not None:
                _bind(session, run_id)
        if run_id is None:
            return _step(call, session_id, session, None, now, runner, environ, fetched)
        with locked_run(run_id) as run:
            if run is None:  # missing or unreadable: never rebuilt, so detach
                log_event("detach", run=run_id, session=session_id, reason="no record")
                session.run_id = None
                return _step(
                    call, session_id, session, None, now, runner, environ, fetched
                )
            if started == run_id and run.sessions and session_id not in run.sessions:
                # Another session bound it between the check and now.
                log_event("bind-lost", session=session_id, run=run_id)
                session.run_id = None
                return _step(
                    call, session_id, session, None, now, runner, environ, fetched
                )
            if session_id not in run.sessions:
                run.sessions.append(session_id)
            return _step(call, session_id, session, run, now, runner, environ, fetched)


def _host(value: str) -> Host:
    for host in HOSTS:
        if value == host:
            return host
    raise ValueError(f"{HOST_ENV} must be claude, codex or grok, not {value!r}")


def _payload(text: str) -> dict[str, object]:
    raw: object = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError("the hook payload is not a JSON object")
    items = cast("dict[object, object]", raw)
    return {str(key): value for key, value in items.items()}


def _report_crash(exc: Exception) -> None:
    try:
        log_event("hook-error", type=type(exc).__name__, message=str(exc))
    except Exception as log_exc:
        # Logging itself failed (for example no HOME); stderr is all that is left.
        _ = sys.stderr.write(f"agent-runs: {exc!r}; logging failed: {log_exc!r}\n")


def main(argv: Sequence[str] | None = None) -> int:
    """Run one hook call from stdin. Always returns 0, so it never blocks a host."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        host = _host(os.environ.get(HOST_ENV, ""))
        payload = _payload(sys.stdin.read())
        reply = handle(
            host,
            args[0] if args else "",
            payload,
            environ=os.environ,
            now=time.time(),
        )
        if reply:
            _ = sys.stdout.write(f"{reply}\n")
    except Exception as exc:
        # A hook must never fail its host; the crash is logged as hook-error.
        _report_crash(exc)
    return 0
