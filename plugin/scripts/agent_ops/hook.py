"""The hook: bind the session to a run, apply the rules, and answer the host.

``hooks/common/hook.py`` selects the host with ``AGENT_RUNS_HOOK_HOST``.
The hook prints nothing when it allows a call and logs crashes as ``hook-error``.

Take the session lock before the run lock. A pause survives until the owner
prompts or resumes the run. Other sessions leave ended runs on an owner prompt,
while leaders leave on their next hook event. See ``scope_gate`` for plan
approval, unit claims, and write scope.
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from agent_ops import (
    gitrun,
    hook_binding,
    isolation,
    ledger,
    ops_telemetry,
    paths,
    release_guard,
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
from agent_ops.config import load_config, shell_deny_reason
from agent_ops.decide import (
    Decision,
    decide,
    loop_wake,
    observe,
    record,
)
from agent_ops.declare import parse_short
from agent_ops.gates import common_dir, git_root
from agent_ops.hook_binding import HOURS_ENV as HOURS_ENV
from agent_ops.hook_binding import START_SECONDS as START_SECONDS
from agent_ops.hosts import (
    HOSTS,
    POST_EVENTS,
    TOOL_EVENTS,
    HookInput,
    Host,
    allowed_while_held,
    deny_text,
    drain_chain,
    ended_text,
    event_from,
    is_read,
    parse,
    render,
    render_block,
    report_write_command,
    save_command,
    wrap_text,
    write_paths,
)
from agent_ops.notify import Notice, notify, send_line, undeclared_report
from agent_ops.progress import progress_stamp
from agent_ops.runs import (
    KEEP_SECONDS,
    SessionState,
    claim_pending,
    create_run,
    detach_session,
    env_run_id,
    first_notice,
    load_run,
    load_session,
    locked_run,
    locked_session,
    log_event,
    note_new_session,
    read_run,
    record_child,
    remember_marker,
    reset_for_run,
    resolve_session,
    retire_pending,
    session_unreadable,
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
STAMP_SECONDS = 30.0
WRAP_BLOCKS = 2  # Stop blocks while wrapping up, before the hook lets it stop
SWEPT_FOLDERS = ("sessions", "pending", "children", "newcomers")
SWEEP_INTERVAL_SECONDS = 3600.0
SWEEP_BUDGET_SECONDS = 0.25
SWEEP_STAMP = ".session-sweep-stamp"
SWEEP_FORCE_ENV = "AGENT_OPS_FORCE_SWEEP"

# Plan 2b hooks in here: each runs at every Stop of a session bound to a run.
# They run under the session and run locks, so one that needs git queues
# that work in AFTER_LOCKS instead of running it.
ON_STOP: list[Callable[[Event, SessionState, Run], None]] = []
# Work queued during one hook call, run once its locks are released, still
# within the call's git budget. ``handle`` empties it on every call.
AFTER_LOCKS: list[Callable[[], None]] = []
# Ends the reason of a session held only because its run record cannot be read.
_HELD_UNREAD = "restore read access if this lasts."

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
    "defect-repeat": frozenset({"gate"}),
    "gate-rate": frozenset({"gate"}),
    "no-tool-turns": frozenset({"turn-end"}),
    "agents-per-item": frozenset({"subagent"}),
    "max-agents": frozenset({"subagent"}),
    "undeclared-agents": frozenset({"subagent"}),
}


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
    environ: Mapping[str, str],
) -> str:
    status = _status(session, run)
    if status == "running":
        if run is not None and event is not None and event.kind == "turn-end":
            from agent_ops import mode_gate

            return mode_gate.route_stop_reply(call, session_id, session, run, event.now)
        return ""
    ident = run.id if run is not None else session_id
    report = run.report if run is not None else undeclared_report(session_id)
    text = _held_text(status, session, ident, report, decision)
    if call.name == "PreToolUse":
        if isolation.is_leader(environ) and _leader_handoff_write(call, environ):
            return ""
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
        if reason.endswith(_HELD_UNREAD):  # no prompt from the owner frees it
            return deny_text(ident, reason, report, resume="")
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
    if status == "paused":
        if not _stale_report(report, session.paused_at):
            text = f"Pause report present at {report}. The owner can resume the run."
        elif not call.stop_hook_active and not session.pause_blocked:
            session.pause_blocked = True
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
    from agent_ops import collide

    AFTER_LOCKS.append(
        partial(
            collide.worker_stop,
            Path(run.units_repo),
            run.id,
            event.session_id,
            event.now,
        )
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
    from agent_ops import rotation_stop

    AFTER_LOCKS.append(
        partial(rotation_stop.launch_detached, ["tick", run.id, "--wake"])
    )


def _rotate_on_stop(call: HookInput, environ: Mapping[str, str]) -> None:
    if not (call.agent_id or call.subagent or call.stop_reason == "shutdown"):
        from agent_ops import rotation_stop

        rotation_stop.queue(environ)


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


def _leader_handoff_write(call: HookInput, environ: Mapping[str, str]) -> bool:
    allowed = isolation.is_leader(environ) or isolation.is_chat(environ)
    if call.name != "PreToolUse" or call.subagent or not allowed:
        return False
    written = write_paths(call)
    if not (written or call.is_shell):
        return False
    from agent_ops import rotation_stop

    handoff = rotation_stop.leader_handoff(environ)
    if handoff.resolve() != handoff:
        return False
    if call.is_shell:
        return report_write_command(call.command, [str(handoff)], call.cwd)
    targets = (Path(call.cwd) / path for path in written)
    return all(not t.is_symlink() and t.resolve() == handoff for t in targets)


def _finish_tool(
    run: Run | None, call: HookInput, session_id: str, environ: Mapping[str, str]
) -> None:
    if run and run.units_repo and call.name in {"PostToolUse", "PostToolUseFailure"}:
        from agent_ops import worker_slots

        try:
            worker_slots.finish_tool(
                Path(run.units_repo),
                run.id,
                session_id,
                environ,
                call.tool_id or call.tool or "unknown",
            )
        except (ValueError, OSError):
            log_event("worker-tool-drain-unknown", run=run.id, session=session_id)


def _active_run(
    run: Run | None,
    session: SessionState,
    session_id: str,
    now: float,
    environ: Mapping[str, str],
) -> Run | None:
    if run is not None and run.status == "ended" and isolation.is_leader(environ):
        detach_session(session_id, session, run)
        session.first_seen = now  # Start a fresh undeclared idle interval.
        run = None
    return run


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
    run = _active_run(run, session, session_id, now, environ)
    _finish_tool(run, call, session_id, environ)
    _renew_coordinator(run, now)
    try:
        mine = scope_gate.renew(session_id, run, now, fetched, environ)
    except scope_gate.RenewalDenied:
        if call.name == "PreToolUse":
            return scope_gate.renewal_denied(call)
        mine = None
    if run is not None:
        scope_gate.record_integrator(session_id, run, fetched)
    reply = _rules_step(call, session_id, session, run, now, runner, stamp, environ)
    if reply:
        return reply
    if (
        run is None
        or run.units_repo is None
        or run.status == "ended"
        or _leader_handoff_write(call, environ)
    ):
        return ""
    state = plan_state(Path(run.units_repo), run.id)
    if run.status == "draining":
        drained = scope_gate.drain_reply(call, session, run, mine)
        if drained is not None and (drained or state.held):
            return drained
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
    environ: Mapping[str, str],
) -> str:
    event = _turn_event(call, session_id, session, run, now)
    owner = event is not None and event.kind == "owner-prompt"
    status = _resume_status(call, session_id, session, run, owner=owner)
    if run is not None and status == "ended" and owner:
        detach_session(session_id, session, run)
        return ""
    if status in ("paused", "ended"):
        _on_stop(event, session, run)
        return _reply(call, event, session, run, session_id, None, environ)
    _progress(call, session, run, now, stamp)
    if _is_wake(call, session):
        loop_wake(session, now)
    if event is None:
        return _reply(call, event, session, run, session_id, None, environ)
    decision = _judge(call, event, session_id, session, run, now, runner)
    _on_stop(event, session, run)
    return _reply(call, event, session, run, session_id, decision, environ)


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
    stale = (session.paused_reason or "").endswith(_HELD_UNREAD)
    if run is not None and (run.status != "paused" or stale):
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


def _sweep_due(root: Path, now: float, *, forced: bool) -> bool:
    if forced:
        return True
    try:
        return now - (root / SWEEP_STAMP).stat().st_mtime >= SWEEP_INTERVAL_SECONDS
    except FileNotFoundError:
        return True


def _touch_sweep_stamp(root: Path, now: float) -> None:
    try:
        root.mkdir(parents=True, exist_ok=True)
        stamp = root / SWEEP_STAMP
        stamp.touch(exist_ok=True)
        os.utime(stamp, (now, now))
    except OSError as exc:
        log_event("sweep-stamp-error", error=str(exc))


def _sweep_folder(folder: Path, cutoff: float, deadline: float | None) -> bool:
    try:
        scan = os.scandir(folder)
    except FileNotFoundError:
        return False
    with scan as entries:
        for entry in entries:
            if deadline is not None and time.monotonic() >= deadline:
                return True
            try:
                if (
                    entry.is_file(follow_symlinks=False)
                    and entry.stat(follow_symlinks=False).st_mtime < cutoff
                ):
                    Path(entry.path).unlink(missing_ok=True)
            except FileNotFoundError:
                continue  # another hook removed it first
    return False


def _sweep(*, force: bool = False) -> bool:
    """Delete session, pending, child and lock files untouched for 7 days."""
    root = paths.state_dir()
    now = time.time()  # file times are wall-clock, whatever the event says
    forced = force or os.environ.get(SWEEP_FORCE_ENV) == "1"
    if not _sweep_due(root, now, forced=forced):
        return False
    _touch_sweep_stamp(root, now)
    cutoff = now - KEEP_SECONDS
    deadline = None if forced else time.monotonic() + SWEEP_BUDGET_SECONDS
    for folder in SWEPT_FOLDERS:
        if _sweep_folder(root / folder, cutoff, deadline):
            break
    return True


def _may_checkpoint(call: HookInput) -> bool:
    if is_read(call):
        return True
    if not call.is_shell:
        return False
    cmd = call.command
    from agent_ops import preempt_hook

    return (
        save_command(cmd)
        or drain_chain(cmd, may_save=True)
        or preempt_hook.checkpoint_agent_ops(cmd)
    )


def _pre_tool_block(call: HookInput, host: Host, environ: Mapping[str, str]) -> str:
    """Deny a PreToolUse call for isolation, shell deny rules, or the message guard."""
    if call.name != "PreToolUse":
        return ""
    iso_call = isolation.PreToolCall(
        call.cwd,
        call.is_shell,
        call.command,
        call.subagent,
        write_paths(call),
        call.tool_input,
        leader_handoff_write=_leader_handoff_write(call, environ),
    )
    # Import each check only while nothing has denied: a failed import must not
    # discard a denial already made.
    reason = isolation.pre_tool_reason(environ, iso_call)
    if not reason:
        from agent_ops import guards

        reason = guards.owner_question(host, environ, call)
    if not reason and call.is_shell and (cmd := call.command):
        blocked = host == "grok" and release_guard.blocks_release(cmd)
        segs = release_guard.subcommands(cmd)
        reason = shell_deny_reason(host, environ, cmd, segs, default_denied=blocked)
        if not reason:
            from agent_ops import message_guard

            reason = message_guard.deny_reason(cmd)
    if not reason:
        from agent_ops import preempt_hook

        reason = preempt_hook.dispatch_checkpoint_reason(environ, may_checkpoint=False)
        if reason and _may_checkpoint(call):
            reason = ""
    return render(host, Decision("pause", [], reason), "PreToolUse") if reason else ""


def _inbox_reply(call: HookInput, now: float) -> str:
    """Leave the lease for a fresh receiver boundary, even on a shared session ID."""
    if call.host != "claude" or call.agent_id or call.subagent:
        return ""
    if call.stop_hook_active or call.stop_reason == "shutdown":
        return ""
    from agent_ops import inbox_hooks

    return inbox_hooks.reply(call.session_id, call.name, now)


def _waiting_notice(call: HookInput, environ: Mapping[str, str]) -> str:
    """Tell a busy Claude worker, once per message, that one is waiting for it."""
    dispatch_id = environ.get("AGENT_OPS_DISPATCH_ID", "").strip()
    if call.host != "claude" or call.agent_id or call.subagent or not dispatch_id:
        return ""
    from agent_ops import message_waiting

    try:
        text = message_waiting.notice(dispatch_id)
    except (OSError, ValueError) as exc:
        log_event("message-notice-error", dispatch=dispatch_id, error=str(exc))
        return ""
    if not text:
        return ""
    note = {"hookEventName": call.name, "additionalContext": text}
    return json.dumps({"hookSpecificOutput": note})


def _prebrief_denial(call: HookInput, environ: Mapping[str, str], begun: float) -> str:
    """The pre-brief audit's block text; the call began at monotonic ``begun``."""
    from agent_ops import prebrief_audit as prebrief

    token = prebrief.STOP_DEADLINE.set(begun + prebrief.HOOK_LIMIT_SECONDS)
    try:
        return prebrief.stop_reason(call.cwd, environ)
    finally:
        prebrief.STOP_DEADLINE.reset(token)


def _finish_stop(
    call: HookInput,
    payload: Mapping[str, object],
    environ: Mapping[str, str],
    now: float,
    begun: float,
) -> str:
    from agent_ops import preempt_hook

    if preempt_hook.is_dispatch_preempted(environ):
        return ""
    if denial := _prebrief_denial(call, environ, begun):
        AFTER_LOCKS.clear()
        return render_block(call.host, denial)
    if offered := _inbox_reply(call, now):
        return offered
    from agent_ops import rotation_stop, stop_defer

    if (brief := stop_defer.on_stop(payload, environ, now)) and brief.wakes_desk:
        rotation_stop.wake_stop_brief(brief.division, brief.id, brief.wake_reason())
    AFTER_LOCKS.append(partial(_rotate_on_stop, call, environ))
    return ""


def _start_event(call: HookInput, host: Host, now: float) -> bool:
    if call.name == "PreToolUse" and call.is_shell and call.command:
        from agent_ops import adhoc

        _ = adhoc.record_pre_tool(
            call.cwd, call.command, host=call.host, session_id=call.session_id, now=now
        )
    if call.name == "SessionStart":
        _sweep()
        note_new_session(call.session_id, call.cwd, now)
        return True
    if call.name == "SubagentStart":
        if host == "grok" and call.child_session:
            record_child(call.child_session, resolve_session(call.session_id))
        return True
    return False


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
    if call.name in {"SessionStart", "Stop"}:
        from agent_ops import context_usage
        from agent_ops.token_usage_store import HookCapture, record_hook_transcript

        context_usage.note_route_transcript(host, call.name, environ, payload)
        _ = record_hook_transcript(
            HookCapture(
                host, call.name, environ, payload, call.cwd, call.session_id, now
            )
        )
    blocked = _pre_tool_block(call, host, environ)
    if blocked:
        return blocked
    if _start_event(call, host, now):
        return ""
    session_id = resolve_session(call.session_id)
    AFTER_LOCKS.clear()  # nothing carries over from an earlier call
    begun = time.monotonic()
    with gitrun.budget():
        try:
            reply = _locked_step(call, session_id, environ, now, runner)
            if call.name == "UserPromptSubmit" and not reply:
                return _inbox_reply(call, now)
            if call.name == "Stop" and not reply:
                return _finish_stop(call, payload, environ, now, begun)
        finally:
            _after_locks()
    if call.name == "PostToolUse" and not reply:
        return _waiting_notice(call, environ)  # last: it marks messages as announced
    return reply


def _locked_step(
    call: HookInput,
    session_id: str,
    environ: Mapping[str, str],
    now: float,
    runner: Runner | None,
) -> str:
    """Bind the session and run the step, under the session then run locks.
    Git work runs first, unlocked (``scope_gate.prefetch``)."""
    started = hook_binding.started_run(call, now)  # a run only this session may join
    initialized = hook_binding.initialized_run(call)
    _tell_of_damage(session_id)
    if not paths.session_file(session_id).exists():
        note_new_session(session_id, call.cwd, now)
        if env_run_id(environ) is None and started is None:
            _ = claim_pending(session_id, call.cwd, now)  # binds it when it claims
    fetched = scope_gate.prefetch(call, session_id, environ, now)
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
            if run is None:
                _without_record(session, session_id, run_id)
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
                hook_binding.remember_initialized_plan(session, run)
            return _step(
                call, session_id, session, run, now, runner, environ, fetched, stamp
            )


def _tell_of_damage(session_id: str) -> None:
    """Alert once when a damaged record is replaced by a paused one, since a
    worker pane may have no owner watching it."""
    if not session_unreadable(session_id):
        return
    with locked_session(session_id) as session:
        # With a run, the run's own status holds any pause.
        reason = None if session.run_id else session.paused_reason
    if reason and first_notice(paths.session_file(session_id)):
        _ = send_line(f"agent-ops session {session_id} is paused. {reason}")


def _alert(line: str) -> None:
    _ = send_line(line)


def _without_record(session: SessionState, session_id: str, run_id: str) -> None:
    """A missing or damaged run is never rebuilt, so detach. One that only
    cannot be read may be paused: keep the binding and hold this session."""
    found, failed = read_run(run_id)
    # A record that loads now failed only for a moment: hold this one call.
    if failed or found is not None:
        path = paths.run_dir(run_id) / "run.json"
        held = (
            f"{path} cannot be read, so the run may be paused. The session "
            f"continues once it can be read; {_HELD_UNREAD}"
        )
        if session.paused_reason == held and first_notice(path):  # a second call
            line = f"agent-ops session {session_id} is held. {held}"
            AFTER_LOCKS.append(partial(_alert, line))
        # An earlier pause keeps its own reason, so it outlasts this hold.
        session.paused_reason = session.paused_reason or held
        return
    if (session.paused_reason or "").endswith(_HELD_UNREAD):
        session.paused_reason = None  # the record is gone: nothing left to wait for
    log_event("detach", run=run_id, session=session_id, reason="no record")
    session.run_id = None


def _known_run(run_id: str, session_id: str) -> str | None:
    try:
        present = (paths.run_dir(run_id) / "run.json").is_file()
    except PermissionError:
        return run_id  # its folder cannot be read: bound, then held
    if not present:
        log_event("unknown-run", session=session_id, run=run_id)
        return None
    with locked_run(run_id) as run:  # session lock first, then run: allowed
        found = run
    failed = False
    if found is None:  # the first read may have failed only for a moment
        found, failed = read_run(run_id)
    if found is not None:
        return run_id if found.status != "ended" else None
    return run_id if failed else None  # bound, then held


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


def _bound_known(
    call: HookInput, session_id: str, environ: Mapping[str, str], now: float
) -> str | None:
    started = hook_binding.started_run(call, now)
    for found in (env_run_id(environ), started):
        known = _known_run(found, session_id) if found is not None else None
        if known is not None:
            if found == started:
                retire_pending(known)
            return known
    return None


def _pick_run(
    call: HookInput, session_id: str, environ: Mapping[str, str], now: float
) -> str | None:
    if known := _bound_known(call, session_id, environ, now):
        return known
    tool = (
        call.tool
        if call.name == "PreToolUse" and not isolation.is_leader(environ)
        else None
    )
    run = detect_markers(call.cwd, session_id, call.host, tool, now=now) or _headless(
        environ, now
    )
    if run is None:
        return None
    create_run(run)
    remember_marker(run.marker, run.id)
    log_event("adopt", run=run.id, session=session_id, source=run.source)
    return run.id


def _rebind_on_start(
    call: HookInput, session: SessionState, session_id: str, now: float
) -> None:
    if session.paused_reason is not None or session.run_id is None:
        return
    old = session.run_id
    started = hook_binding.started_run(call, now)
    if started is None or started == old:
        return
    with locked_run(old) as previous:
        if previous is not None and previous.status == "paused":
            return
        if previous is None and read_run(old) != (None, False):
            return  # it may be paused
        if previous is not None:
            previous.sessions = [s for s in previous.sessions if s != session_id]
    reset_for_run(session, started)
    retire_pending(started)
    log_event("rebind", session=session_id, run=started, previous=old)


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


def _while_loading(exc: Exception) -> bool:
    """Whether a module loaded on first use raised this, not the call itself."""
    if isinstance(exc, (ImportError, SyntaxError)):
        return True
    trace = exc.__traceback__
    while trace is not None:
        if trace.tb_frame.f_code.co_name == "<module>":
            return True
        trace = trace.tb_next
    return False


def _report_crash(exc: Exception) -> None:
    try:
        log_event("hook-error", type=type(exc).__name__, message=str(exc))
    except Exception as log_exc:
        # Logging itself failed (for example no HOME); stderr is all that is left.
        _ = sys.stderr.write(f"agent-ops: {exc!r}; logging failed: {log_exc!r}\n")


def main(argv: Sequence[str] | None = None) -> int:
    """Run one hook call from stdin. Always returns 0, so it never blocks a host."""
    args = list(sys.argv[1:] if argv is None else argv)
    with ops_telemetry.measure(
        "hook", args[0] if args else "", os.environ.get(HOST_ENV, "")
    ) as sample:
        sample.code = 0
        return _run_hook(args, sample)


def _run_hook(args: list[str], sample: ops_telemetry.Result) -> int:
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
        import logging

        diagnostic = RuntimeError(type(exc).__name__).with_traceback(exc.__traceback__)
        logging.getLogger(__name__).debug(
            "Unexpected hook failure", exc_info=diagnostic
        )
        # A hook must never fail its host; the crash is logged as hook-error.
        sample.failed = True
        what = "cannot load the hook" if _while_loading(exc) else "the hook failed"
        _ = sys.stderr.write(f"agent-ops: {what}: {exc!r}\n")
        _report_crash(exc)
    return 0
