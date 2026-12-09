"""The hook: bind the session to a run, apply the rules, and answer the host.

``hooks/common/hook.py`` calls ``main`` for every registered hook event, with
``AGENT_RUNS_HOOK_HOST`` naming the host. ``main`` always exits 0 and prints
nothing when it allows a call; a crash logs ``hook-error`` and allows.

A session is bound to a run by the first of these that applies:

1. it is already bound;
2. ``AGENT_RUNS_RUN_ID`` in the agent's environment;
3. its own shell call ran ``agent-ops start`` (the command itself, not a
   mention of it) and the first output line names a run created in the last
   60 s that no session has joined;
4. a pending run in the same cwd, for a brand-new session;
5. a marker that adopts a run already under way (``adopt.detect_markers``);
6. ``AGENT_RUNS_HOURS``, which declares a headless run.

Otherwise the session is undeclared. Locks are taken session first, then run.
A paused session is never bound, rebound or adopted: only the owner's prompt
or ``agent-ops resume`` lifts a pause. A session bound to a run whose record
is missing or unreadable is detached and goes on undeclared.

While a run is paused or ended, or an undeclared session is paused, the hook
counts nothing and denies every tool call except reads and writes to the
run's report. A run that is wrapping up may also ``git add`` and ``git
commit``. The owner's next prompt resumes a paused run; for an ended run it
detaches the session, which goes on undeclared.

A run with units (``agent-ops units init``) also gets the plan approval
gate. Once the plan is authorized, a session claims the unit named by
``AGENT_RUNS_UNIT`` on its first call, renews its claim, and stays inside its
unit's modules. Those gates live in ``scope_gate``.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from agent_ops import (
    adhoc,
    briefs,
    collide,
    context_usage,
    gitrun,
    isolation,
    ledger,
    mode_gate,
    paths,
    scope_gate,
    units,
)
from agent_ops.adopt import (
    DEFAULT_HOURS,
    HOUR,
    LOOP_TOOLS,
    coordinator_deadline,
    detect_markers,
)
from agent_ops.config import load_config
from agent_ops.decide import (
    Decision,
    decide,
    loop_wake,
    observe,
    record,
)
from agent_ops.declare import parse_short
from agent_ops.gates import common_dir, git_root
from agent_ops.hosts import (
    HOSTS,
    POST_EVENTS,
    TOOL_EVENTS,
    HookInput,
    Host,
    allowed_while_held,
    deny_text,
    ended_text,
    event_from,
    parse,
    render,
    render_block,
    save_command,
    wrap_text,
    write_paths,
)
from agent_ops.notify import Notice, notify, undeclared_report
from agent_ops.progress import progress_stamp
from agent_ops.runs import (
    KEEP_SECONDS,
    SessionState,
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
    reset_for_run,
    resolve_session,
    retire_pending,
)
from agent_ops.tiers import parse_mode
from agent_ops.units import (
    plan_state,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.decide import Event
    from agent_ops.declare import Run
    from agent_ops.notify import Runner

type Status = Literal["running", "paused", "wrapping-up", "ended"]

HOST_ENV = "AGENT_RUNS_HOOK_HOST"
HOURS_ENV = "AGENT_RUNS_HOURS"
STAMP_SECONDS = 30.0
WRAP_BLOCKS = 2  # Stop blocks while wrapping up, before the hook lets it stop
START_SECONDS = 60.0  # a started run binds only this soon after it was created
SWEPT_FOLDERS = ("sessions", "pending", "children", "newcomers")

# Plan 2b hooks in here: each runs at every Stop of a session bound to a run.
# They run under the session and run locks, so one that needs git queues
# that work in AFTER_LOCKS instead of running it.
ON_STOP: list[Callable[[Event, SessionState, Run], None]] = []
# Work queued during one hook call, run once its locks are released, still
# within the call's git budget. ``handle`` empties it on every call.
AFTER_LOCKS: list[Callable[[], None]] = []

_DESCRIBED = re.compile(
    r'Run (?:(r-\d{8}-\d{4}-[0-9a-f]{4})|"[^"\n]*" \((r-\d{8}-\d{4}-[0-9a-f]{4})\)):'
)
_EXIT_LINE = re.compile(r"exit: (\d+)")
_UNSAFE_COMMAND = re.compile(r"[;&|<>`#\n\r]|\$\(")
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


def _described_id(line: str) -> str | None:
    match = _DESCRIBED.match(line)
    if match is None:
        return None
    return match.group(1) or match.group(2)


def _is_spawn_route(command: str) -> bool:
    try:
        return "--spawn-route" in shlex.split(command)
    except ValueError:
        return "--spawn-route" in command


def _started_run(call: HookInput, now: float) -> str | None:
    """Ruling E: the run this session's own ``agent-ops start`` just made.

    The id comes only from the first output line, ``describe()``'s ``Run ...``
    header. ``--spawn-route`` starts a separate route session so it never binds
    the caller. Grok puts an ``exit: <code>`` line before the output; it is
    skipped when the code is 0 and refuses the bind otherwise. The run must be
    live, made in the last 60 s, with no session yet, so a command that merely
    mentions ``agent-ops start`` or prints another run's id binds nothing.
    """
    if call.name != "PostToolUse" or not call.is_shell:
        return None
    if not scope_gate.is_agent_ops(call.command, "start"):
        return None
    if _is_spawn_route(call.command):
        return None
    lines = call.output.splitlines()
    if lines:
        leading = _EXIT_LINE.fullmatch(lines[0])
        if leading is not None:
            if int(leading.group(1)) != 0:
                return None
            lines = lines[1:]
    run_id = _described_id(lines[0]) if lines else None
    if run_id is None:
        return None
    run = load_run(run_id)
    if run is None or run.status == "ended" or run.sessions:
        return None
    if not 0.0 <= now - run.created <= START_SECONDS:
        return None
    return run.id


def _initialized_run(call: HookInput) -> str | None:
    """The run a successful direct ``units init`` call just initialized.

    Codex can give a command a one-call ``AGENT_RUNS_RUN_ID`` assignment.
    That reaches the CLI but not its next hook event. Accept only that
    unchained command form and its own ``Run <id>:`` output.
    """
    if call.name != "PostToolUse" or not call.is_shell or call.failed is True:
        return None
    if not _is_direct_units_init(call.command):
        return None
    run = _run_from_output(call.output)
    return run.id if run is not None and run.status != "ended" else None


def _is_direct_units_init(command: str) -> bool:
    """Whether ``command`` is one unchained units-init invocation."""
    if _UNSAFE_COMMAND.search(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    index = 1 if words and words[0].startswith("AGENT_RUNS_RUN_ID=") else 0
    return (
        len(words) >= index + 3
        and Path(words[index]).name == "agent-ops"
        and words[index + 1 : index + 3] == ["units", "init"]
    )


def _run_from_output(output: str) -> Run | None:
    """Return the live run named by a successful Agent Ops output line."""
    found = next(
        (rid for line in output.splitlines() if (rid := _described_id(line))), None
    )
    return load_run(found) if found is not None else None


def _remember_initialized_plan(session: SessionState, run: Run) -> None:
    """Keep the changed revision this session showed to the owner."""
    if run.units_repo is None:
        return
    state = plan_state(Path(run.units_repo), run.id)
    if state.units is None:
        return
    approval = state.approval
    session.pending_plan_sha = (
        ""
        if approval is not None and approval.plan_sha == state.units.plan_sha
        else state.units.plan_sha
    )


def _known_run(run_id: str, session_id: str) -> str | None:
    """The id when the run exists and has not ended; a session never joins an
    ended run, so one detached by the owner stays detached."""
    if not (paths.run_dir(run_id) / "run.json").is_file():
        log_event("unknown-run", session=session_id, run=run_id)
        return None
    with locked_run(run_id) as run:  # session lock first, then run: allowed
        usable = run is not None and run.status != "ended"
    return run_id if usable else None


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
    """Ruling E wins over an earlier binding: the session's own ``agent-ops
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
    reset_for_run(session, started)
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


@dataclass(frozen=True)
class _Stamp:
    """A ``progress_stamp`` taken before the locks, for one run."""

    run_id: str
    repos: tuple[str, ...]  # the run's repos, with this call's repo if new
    value: tuple[float, str]


def _stamp_due(call: HookInput, session: SessionState, now: float) -> bool:
    """Whether this call stamps: after real work, at most every 30 s, and
    once as the baseline when a session joins a run."""
    if session.stamp_checked is None:
        return True
    worked = call.name == "Stop" or (
        call.name in POST_EVENTS and (call.is_shell or bool(write_paths(call)))
    )
    return worked and now - session.stamp_checked >= STAMP_SECONDS


def _with_repo(repos: Sequence[str], root: str) -> list[str]:
    """``repos`` and ``root``, unless a listed repo shares its git common dir:
    one ``git log`` over all branches covers every worktree of a repo."""
    found = list(repos)
    if not root or root in found:
        return found
    common = common_dir(Path(root))
    if common is not None and any(common_dir(Path(r)) == common for r in found):
        return found
    return [*found, root]


def _prefetch_stamp(
    call: HookInput,
    session_id: str,
    environ: Mapping[str, str],
    started: str | None,
    now: float,
) -> _Stamp | None:
    """Take the stamp ``_progress`` will want, before the locks and within
    the call's git budget. None when no stamp is due or the run is unknown
    yet; ``_progress`` then leaves the stamp to a later call."""
    saved = load_session(session_id)
    run_id = (saved.run_id if saved is not None else None) or env_run_id(environ)
    run = load_run(run_id or started or "") if (run_id or started) else None
    if run is None or run.status in ("paused", "ended"):
        return None
    if not _stamp_due(call, saved or SessionState(), now):
        return None
    repos = _with_repo(run.repos, git_root(call.cwd))
    return _Stamp(run.id, tuple(repos), progress_stamp(run, repos))


def _progress(
    call: HookInput,
    session: SessionState,
    run: Run | None,
    now: float,
    stamp: _Stamp | None,
) -> None:
    """Keep the stamp ``_prefetch_stamp`` took, when one is due.

    Real work is a finished shell or write call, or a Stop. The stamp is kept
    in the session, so the next observed event sees a change even when this
    call counts as nothing. The first stamp after a session joins a run is
    its baseline, not progress.
    """
    if run is None or not _stamp_due(call, session, now):
        return
    if stamp is None or stamp.run_id != run.id:
        return  # no fresh stamp for this run; a later call takes it
    baseline = session.stamp_checked is None
    for repo in stamp.repos:
        run.repos[:] = _with_repo(run.repos, repo)
    session.stamp_checked = now
    session.stamp_latest, session.stamp_fingerprint = stamp.value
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
        if run is not None and event is not None and event.kind == "turn-end":
            return mode_gate.route_stop_reply(call, session_id, session, run, event.now)
        return ""
    ident = run.id if run is not None else session_id
    report = run.report if run is not None else undeclared_report(session_id)
    text = _held_text(status, session, ident, report, decision)
    if call.name == "PreToolUse":
        return _held_tool_reply(call, status, report, text)
    if event is None or event.kind != "turn-end":
        return ""
    return _held_stop_reply(call, session, status, report, text)


def _held_text(
    status: Status,
    session: SessionState,
    ident: str,
    report: str,
    decision: Decision | None,
) -> str:
    """The deny text for a paused, wrapping-up or ended run or session."""
    if status == "paused":
        reason = session.paused_reason or "The run is paused."
        if decision is not None and decision.action == "pause":
            reason = decision.reason
        return deny_text(ident, reason, report)
    if status == "wrapping-up":
        reason = "The deadline has passed."
        if decision is not None and decision.action == "wrap-up":
            reason = decision.reason
        return wrap_text(ident, reason, report)
    return ended_text(ident, report)


def _held_tool_reply(call: HookInput, status: Status, report: str, text: str) -> str:
    """A held run's answer to a tool call: reads and report writes pass."""
    if allowed_while_held(call, [report]):
        return ""
    if status == "wrapping-up" and call.is_shell and save_command(call.command):
        return ""  # the last work may still be committed
    return render(call.host, Decision("pause", reason=text), "PreToolUse")


def _held_stop_reply(
    call: HookInput, session: SessionState, status: Status, report: str, text: str
) -> str:
    """A held run's answer to a Stop."""
    if status == "wrapping-up":
        return _wrap_stop_reply(call, session, report, text)
    if (
        status == "paused"
        and not call.stop_hook_active
        and not session.pause_blocked
        and _stale_report(report, session.paused_at)
    ):
        session.pause_blocked = True  # one block per pause, then it stops
        return render_block(call.host, text)
    return render(call.host, Decision("pause", reason=text), "Stop")


def _wrap_stop_reply(
    call: HookInput, session: SessionState, report: str, text: str
) -> str:
    """Block a wrapping-up Stop until the report exists, at most WRAP_BLOCKS times."""
    if Path(report).is_file():
        return ""
    if call.stop_hook_active or session.wrap_blocks >= WRAP_BLOCKS:
        return render(call.host, Decision("end", reason=text), "Stop")
    session.wrap_blocks += 1
    return render(call.host, Decision("wrap-up", reason=text), "Stop")


def _stale_report(report: str, paused_at: float | None) -> bool:
    """True when the report is missing, empty, or older than the pause."""
    try:
        info = Path(report).stat()
    except OSError:
        return True
    return info.st_size == 0 or (paused_at is not None and info.st_mtime < paused_at)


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


_STRIP_TICK_ENV = frozenset(
    {"CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "AGENT_RUNS_UNIT"}
)


def _launch_detached_tick(run_id: str) -> None:
    """Spawn a detached, sessionless ``agent-ops tick <run_id> --wake``."""
    cmd = Path(__file__).resolve().parent.parent / "agent-ops"
    if not cmd.is_file():
        return
    env = {k: v for k, v in os.environ.items() if k not in _STRIP_TICK_ENV}
    _ = subprocess.Popen(
        [str(cmd), "tick", run_id, "--wake"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=env,
    )


def _tick_on_stop(_event: Event, session: SessionState, run: Run) -> None:
    """Queue a detached T0 tick when a worker session finishes a turn."""
    if (
        os.environ.get("AGENT_RUNS_NO_TICK")
        or not session.held_unit
        or run.units_repo is None
        or run.status != "running"
        or run.draining_since is not None
    ):
        return
    AFTER_LOCKS.append(partial(_launch_detached_tick, run.id))


ON_STOP.append(_collisions_on_stop)
ON_STOP.append(_tick_on_stop)


def _after_locks() -> None:
    """Run the queued work. A failure is logged, never lost with the reply."""
    while AFTER_LOCKS:
        work = AFTER_LOCKS.pop(0)
        try:
            work()
        except Exception as exc:
            # Queued checks only inform; the call's answer must still go out.
            log_event("after-locks-error", type=type(exc).__name__, message=str(exc))


def _renew_coordinator(run: Run | None, now: float) -> None:
    """Move a running coordinator worker's deadline to its status file's
    modification time plus 12 h. A missing file leaves the deadline alone.
    A renewed deadline still ahead clears a wrap-up start left by an earlier
    pass, so the grace is never measured from it."""
    if run is None or run.source != "coordinator" or run.status != "running":
        return
    renewed = coordinator_deadline(run)
    if renewed is None:
        return
    run.deadline = renewed
    if renewed > now:
        run.wrap_started = None


def _step(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run | None,
    now: float,
    runner: Runner | None,
    environ: Mapping[str, str],
    fetched: scope_gate.Fetched,
    stamp: _Stamp | None = None,
) -> str:
    _renew_coordinator(run, now)
    mine = scope_gate.renew(session_id, run, now)
    if run is not None:
        scope_gate.record_integrator(session_id, run, fetched)
    reply = _rules_step(call, session_id, session, run, now, runner, stamp)
    if reply:
        return reply
    if run is None or run.units_repo is None or run.status == "ended":
        return ""
    if run.status == "draining":
        drained = scope_gate.drain_reply(call, session, run, mine)
        if drained is not None:
            return drained
    state = plan_state(Path(run.units_repo), run.id)
    reply = scope_gate.plan_step(call, session_id, session, run, now, state)
    if reply:
        return reply
    return scope_gate.claim_step(
        call, session_id, session, run, now, state, environ, fetched, mine
    )


def _rules_step(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run | None,
    now: float,
    runner: Runner | None,
    stamp: _Stamp | None,
) -> str:
    event = _turn_event(call, session_id, session, run, now)
    owner = event is not None and event.kind == "owner-prompt"
    status = _resume_status(call, session_id, session, run, owner=owner)
    if run is not None and status == "ended" and owner:
        log_event("detach", run=run.id, session=session_id)
        run.sessions = [s for s in run.sessions if s != session_id]
        session.run_id = None
        return ""
    if status in ("paused", "ended"):
        _on_stop(event, session, run)
        return _reply(call, event, session, run, session_id, None)
    _progress(call, session, run, now, stamp)
    if _is_wake(call, session):
        loop_wake(session, now)
    if event is None:
        return _reply(call, event, session, run, session_id, None)
    decision = _judge(call, event, session_id, session, run, now, runner)
    _on_stop(event, session, run)
    return _reply(call, event, session, run, session_id, decision)


def _turn_event(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run | None,
    now: float,
) -> Event | None:
    """Note the call's turn, cron prompts and an outside resume; its event."""
    if call.name == "Stop" and call.cron_prompts is not None and not call.agent_id:
        session.cron_prompts = list(call.cron_prompts)
    _note_turn(call, session, session_id)
    if run is not None and run.status != "paused":
        session.paused_reason = None  # resumed elsewhere, e.g. agent-ops resume
        session.paused_at = None
    return event_from(
        call, now, cron_prompts=session.cron_prompts, session_id=session_id
    )


def _resume_status(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run | None,
    *,
    owner: bool,
) -> Status:
    """The status this call sees: the owner's prompt resumes a pause."""
    status = _status(session, run)
    if status != "paused":
        session.pause_blocked = False
    if call.name == "UserPromptSubmit" and not (call.agent_id or call.subagent):
        session.system_turn = not owner  # observe() clears it for the owner
    if owner and status == "paused":
        log_event("resume", run=run.id if run is not None else None, session=session_id)
        session.pause_blocked = False
        return "running"  # observe() clears the pause
    return status


_STALL_RULES = frozenset({"no-progress", "repeat-call", "ping-pong"})


def log_stall(decision: Decision, session_id: str, run: Run | None, now: float) -> None:
    """Bridge stall decisions from pure ``decide.py`` into the run ledger."""
    rules = [r for r in decision.would if r in _STALL_RULES]
    if decision.action == "pause":
        for rule in _STALL_RULES:
            if rule in decision.reason and rule not in rules:
                rules.append(rule)
    folder = (
        units.units_dir(Path(run.units_repo), run.id)
        if rules and run is not None and run.units_repo is not None
        else None
    )
    if folder is None:
        return
    for rule in rules:
        ledger.append(
            folder,
            "stall",
            now,
            rule=rule,
            action=decision.action,
            session=session_id,
            reason=decision.reason,
        )


def _judge(
    call: HookInput,
    event: Event,
    session_id: str,
    session: SessionState,
    run: Run | None,
    now: float,
    runner: Runner | None,
) -> Decision:
    """Observe the event, decide on it, record and log the decision."""
    if run is not None and run.source == "loop" and call.tool in LOOP_TOOLS:
        run.deadline = max(run.deadline, now + DEFAULT_HOURS * HOUR)
    progress = (session.stamp_latest, session.stamp_fingerprint)
    cfg = load_config()
    observe(event, session, run, progress, cfg)
    decision = decide(event, session, run, progress, cfg)
    before = run.status if run is not None else None
    record(decision, session, run, now)
    log_stall(decision, session_id, run, now)
    _log_would(decision, event, session, session_id, run)
    if decision.action == "pause":
        notify(
            run, Notice("pause", decision.reason), session_id=session_id, runner=runner
        )
    elif (
        run is not None
        and run.status != before
        and decision.action in ("wrap-up", "end")
    ):
        by = "deadline" if decision.action == "end" else None
        notice = Notice(decision.action, decision.reason, by)
        notify(run, notice, session_id=session_id, runner=runner)
    return decision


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
    context_usage.note_route_transcript(host, call.name, environ, payload)
    if call.name == "PreToolUse":
        iso_reason = isolation.pre_tool_reason(
            environ,
            cwd=call.cwd,
            is_shell=call.is_shell,
            command=call.command,
            subagent=call.subagent,
            writes=write_paths(call),
            tool_input=call.tool_input,
        )
        if iso_reason:
            return render(host, Decision("pause", [], iso_reason), "PreToolUse")
    if call.name == "PreToolUse" and call.is_shell and call.command:
        _ = adhoc.record_pre_tool(
            call.cwd, call.command, host=call.host, session_id=call.session_id, now=now
        )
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
            reply = _locked_step(call, session_id, environ, now, runner)
            if call.name == "Stop" and not reply:
                _ = briefs.auto_brief_on_stop(environ, now=now)
            return reply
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
    Git work runs first, unlocked (``scope_gate.prefetch``)."""
    started = _started_run(call, now)  # a run only this session may join
    initialized = _initialized_run(call)
    if not paths.session_file(session_id).exists():
        note_new_session(session_id, call.cwd, now)
        if env_run_id(environ) is None and started is None:
            _ = claim_pending(session_id, call.cwd, now)  # binds it when it claims
    fetched = scope_gate.prefetch(call, session_id, environ)
    stamp = _prefetch_stamp(call, session_id, environ, started, now)
    with locked_session(session_id) as session:
        _rebind_on_start(call, session, session_id, now)
        run_id = session.run_id
        if run_id is None and session.paused_reason is None:
            run_id = initialized or _pick_run(call, session_id, environ, now)
            if run_id is not None:
                reset_for_run(session, run_id)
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
            _bind_env_mode(session_id, session, run, environ)
            if initialized == run.id:
                _remember_initialized_plan(session, run)
            return _step(
                call, session_id, session, run, now, runner, environ, fetched, stamp
            )


def _bind_env_mode(
    session_id: str, session: SessionState, run: Run, environ: Mapping[str, str]
) -> None:
    raw = "" if session.mode else environ.get("AGENT_RUNS_MODE", "").strip()
    if not raw:
        return
    try:
        parsed = parse_mode(raw)
    except ValueError:
        return
    if parsed in run.mode_sessions and run.mode_sessions[parsed] != session_id:
        return
    run.mode_sessions[parsed] = session_id
    session.mode = parsed
    log_event("mode-bound", run=run.id, session=session_id, mode=parsed)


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
        _ = sys.stderr.write(f"agent-ops: {exc!r}; logging failed: {log_exc!r}\n")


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
