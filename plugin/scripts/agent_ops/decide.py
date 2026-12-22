"""The stop rules: update a session's counters, then decide on one hook call.

A hook calls ``observe`` and then ``decide`` once per event, and ``record``
to keep the result. ``decide`` is pure. Rules are judged on the session's
next call, never by a background clock, because a session waiting at a gate
makes no calls at all.

Declared runs get the stuck rules, numbered as in the plan:

1. ``no-progress``: no progress for ``stuck_minutes``. The clock runs from
   the latest of the last progress, the last owner prompt and the run start.
2. ``gate-repeat``: the same gate failure 3 times in a row. A passing gate
   run, or a write to a covered file (code in one of the run's repos, outside
   ``.superpowers/``, ``docs/`` and ``progress*`` files), resets the streak.
   ``defect-repeat``: one defect failed the same way after 4 repair attempts.
   A defect is a gate, repo and first failure line; an attempt is a failure
   that follows a covered write. New evidence restarts the count, a passing
   run of that gate closes the defect, and a covered write does not reset it.
3. ``repeat-call`` and ``ping-pong``: one finished call 4 times in a row, or
   two alternating for 6 cycles. A finished call is its tool, input and
   output, seen after it ran (an event with an ``outcome``), so polling whose
   output changes is not a repeat. Each agent keeps its own history (the main
   agent's id is empty), because parallel subagents share their parent's
   session id; at most ``MAX_TRACKED_AGENTS`` agents are kept. A ``/loop`` or
   cron wake clears the history.
4. ``no-tool-turns``: 3 turns in a row with no tool call. Only turns that
   follow an owner prompt or a goal continuation count; a turn started by a
   system prompt (a task notification, an agent message, a wake) neither
   counts nor resets the count.
5. ``agents-per-item``: more than ``agents_per_item`` subagents since the
   last progress or owner prompt.
6. ``deadline``: wrap up at the deadline, end 15 minutes later. When this
   rule is enforced and the deadline has passed, ``decide`` judges it alone,
   so a run that is wrapping up still ends. The hook never calls ``decide``
   for a paused run, so a paused run stays paused past its deadline until the
   owner resumes or ends it. In observe mode the deadline only logs.
7. ``max-agents``: more than ``max_agents`` subagents in the whole run.

``gate-rate`` caps each gate in each repo at ``gate_runs_per_hour`` runs in
any hour, over the whole run. Progress never lifts it or ``max-agents``. An
owner prompt resumes a paused run, restarts the stuck clock and resets the
per-item subagent count; it does not lift the gate streak, which only a
passing gate run or covered-file change resets, or the defect records. A loop wake in a ``loop`` run
restarts the stuck clock too, but is not progress. Undeclared sessions get
rule 3, ``undeclared-idle`` and ``undeclared-agents``. ``reread`` only logs.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from agent_ops.config import Config, Rule
    from agent_ops.declare import Run
    from agent_ops.runs import SessionState

Kind = Literal["owner-prompt", "subagent", "gate", "tool", "turn-end", "result"]
# "deny" refuses one tool call and leaves the run alone; only plan_gate gives it.
Action = Literal["allow", "deny", "pause", "wrap-up", "end"]

WRAP_UP_SECONDS = 15 * 60
GATE_WINDOW_SECONDS = 3600.0
REPEAT_CALLS = 4
PING_PONG_CYCLES = 6
NO_TOOL_TURNS = 3
GATE_REPEATS = 3
DEFECT_ATTEMPTS = 4
DEFECT_MEMORY = 8
CALL_MEMORY = 2 * PING_PONG_CYCLES
MAX_TRACKED_AGENTS = 32
READ_MEMORY = 64
_STRENGTH: dict[Action, int] = {
    "allow": 0,
    "deny": 0,
    "wrap-up": 1,
    "pause": 2,
    "end": 3,
}
HELD_PREFIXES = ("docs/", ".superpowers/")


@dataclass(frozen=True)
class Event:
    """One hook call, already translated from the host's JSON.

    Call ``observe`` once per tool call, with its output when there is one,
    so gate failures and counts are seen exactly once. ``outcome`` is set only
    after a call ran: a hash of its tool, input and output. A ``result``
    event carries only that, for a call already counted before it ran.
    """

    kind: Kind
    session_id: str
    cwd: str
    tool: str
    input_hash: str
    output_tail: str
    subagent_type: str
    now: float
    path: str = ""
    total_lines: int = 0
    full_read: bool = False
    mtime: float = 0.0
    failed: bool | None = None  # None: the host gave no exit code
    is_write: bool = False
    is_read: bool = False
    agent_id: str = ""
    gate: str = ""  # gates.gate_name() of the command, for the hourly cap
    repo: str = ""  # gates.git_root() of the cwd, for the hourly cap
    outcome: str = ""


@dataclass(frozen=True)
class Decision:
    """What the hook should do. ``would`` names rules that fired in observe mode."""

    action: Action
    would: list[str] = field(default_factory=list[str])
    reason: str = ""
    allow_paths: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class _Fired:
    rule: Rule
    action: Action
    reason: str


@dataclass(frozen=True)
class PlanCall:
    """A PreToolUse call in a run with units, as the hook read it (plan 2b).

    ``held`` says why the plan does not hold yet; empty when it is approved
    and ``units.json`` matches the approved copy. ``targets`` are the files
    the call writes, each relative to its repo root, or empty when the file
    is in no repo. ``commit`` is set for a shell command that runs
    ``git commit``. ``store`` is set for a write, or a shell command that
    writes, aimed at the hook's state folder or the repo's units folder.
    """

    held: str
    targets: tuple[str, ...] = ()
    commit: bool = False
    store: bool = False


STORE_REASON = (
    "The agent-ops state folder and the units folder are written only by "
    "agent-ops itself. Use `agent-ops units done <id>` to finish a unit, "
    "and `agent-ops units restore` to undo a change to units.json. If the "
    "plan itself changed, run `agent-ops units init <plan.md>` and ask the "
    "owner to approve it again."
)


# ---------------------------------------------------------------------- observe


def observe(
    event: Event,
    session: SessionState,
    run: Run | None,
    progress: tuple[float, str],
    cfg: Config,
) -> None:
    """Update the session's and the run's counters for one event, before ``decide``.

    ``progress`` is ``progress_stamp``'s result, or the session's stored
    ``(last_progress, progress_fingerprint)`` when the hook skipped git.

    This mutates both records, so the caller holds both locks for the whole
    observe, decide and record sequence, always taking the session's lock
    first and the run's second (``locked_session`` then ``locked_run``).
    """
    now = event.now
    first_call = session.first_seen is None
    if first_call:
        session.first_seen = now
    fingerprint = progress[1]
    if fingerprint and fingerprint != session.progress_fingerprint:
        # What a session sees on its first call is its baseline, not progress.
        if not first_call:
            session.last_progress = now
            session.agents_since_progress = 0
        session.progress_fingerprint = fingerprint
    if run is not None and now >= run.deadline and run.wrap_started is None:
        run.wrap_started = now
    if event.kind == "owner-prompt":
        owner_prompt(session, run, now)
    elif event.kind == "turn-end":
        if not session.system_turn:  # a system-started turn is not judged
            used = session.tool_in_turn
            session.turns_without_tool = 0 if used else session.turns_without_tool + 1
        session.tool_in_turn = False
    elif event.kind != "result":
        _call(event, session, run, cfg)
    if event.outcome:
        _remember(event, session)


def owner_prompt(session: SessionState, run: Run | None, now: float) -> None:
    """The owner is back: resume, and restart the stuck clock.

    A typed owner prompt and ``agent-ops resume`` both call this.

    The call history and the turn count restart too, because a turn that
    answers the owner is not a loop, and so does the per-item subagent count,
    because the owner has seen the work. The gate streak is left alone.
    """
    session.last_owner_prompt = now
    session.paused_reason = None
    session.paused_at = None
    if run is not None and run.status == "paused":
        run.status = "running"
    session.recent_calls = {}
    session.turns_without_tool = 0
    session.tool_in_turn = False
    session.system_turn = False
    session.agents_since_progress = 0


def loop_wake(session: SessionState, now: float) -> None:
    """A ``/loop`` or cron wake: a loop's check runs again by design.

    The call history restarts, so the check and its wake are not a repeat or
    a ping-pong. For a ``loop`` run the wake also restarts the stuck clock
    (``_declared_rules``); it is not progress, so the per-item subagent count
    stays.
    """
    session.recent_calls = {}
    session.last_wake = now


def _covered(event: Event, run: Run | None) -> bool:
    """Whether a write changed a file a gate covers."""
    if not event.is_write or not event.path:
        return False
    target = Path(os.path.normpath(Path(event.cwd) / event.path))
    roots = (run.repos if run is not None else []) or [event.cwd]
    from agent_ops.progress import counts_as_code

    for root in roots:
        try:
            relative = target.relative_to(os.path.normpath(root))
        except ValueError:
            continue
        return counts_as_code(relative.as_posix())
    return False


def _remember(event: Event, session: SessionState) -> None:
    """Add a finished call to its agent's history, keeping the newest agents."""
    calls = session.recent_calls
    history = calls.pop(event.agent_id, [])
    calls[event.agent_id] = [*history, event.outcome][-CALL_MEMORY:]
    while len(calls) > MAX_TRACKED_AGENTS:
        del calls[next(iter(calls))]


def _call(event: Event, session: SessionState, run: Run | None, cfg: Config) -> None:
    session.tool_in_turn = True
    session.turns_without_tool = 0
    if event.kind == "subagent":
        session.agents += 1
        session.agents_since_progress += 1
        if run is not None:
            run.agents += 1
    elif event.kind == "gate":
        _gate(event, session, run)
    if _covered(event, run):
        session.gate_signatures = []
        for entry in session.defects.values():
            entry[2] = True
    if event.full_read and event.path and event.total_lines >= cfg.reread_min_lines:
        _read(event, session)


def _gate(event: Event, session: SessionState, run: Run | None) -> None:
    now = event.now
    if run is not None:
        times: dict[str, list[float]] = {}
        for name, stamps in run.gate_times.items():
            kept = [t for t in stamps if now - t < GATE_WINDOW_SECONDS]
            if kept:
                times[name] = kept
        name = event.gate or "gate"
        if event.repo:
            name = f"{name}@{event.repo}"
        times[name] = [*times.get(name, []), now]
        run.gate_times = times
    from agent_ops.signature import gate_signature, looks_failed

    failed = (
        event.failed if event.failed is not None else looks_failed(event.output_tail)
    )
    gate_key = f"{event.gate or 'gate'}@{event.repo}:"
    if not failed:
        session.gate_signatures = []
        session.defects = {
            k: v for k, v in session.defects.items() if not k.startswith(gate_key)
        }
        return
    _defect(event, session)
    signature = gate_signature(event.output_tail)
    streak = session.gate_signatures
    if streak and streak[-1] != signature:
        streak = []
    session.gate_signatures = [*streak, signature][-GATE_REPEATS:]


def _defect(event: Event, session: SessionState) -> None:
    """Count repair attempts on the defect this failing gate run reports."""
    from agent_ops.signature import defect

    key, evidence = defect(event.gate or "gate", event.repo, event.output_tail)
    entry = session.defects.pop(key, None)
    if entry is None or entry[0] != evidence:
        attempts = 1
    else:
        attempts = int(entry[1]) + (1 if entry[2] else 0)
    session.defects[key] = [evidence, attempts, False]
    while len(session.defects) > DEFECT_MEMORY:
        del session.defects[next(iter(session.defects))]


def _read(event: Event, session: SessionState) -> None:
    """Count full reads of a big file; a new modification time starts over."""
    before = session.reads.pop(event.path, None)
    count = before[1] if before is not None and before[0] == event.mtime else 0.0
    session.reads[event.path] = [event.mtime, count + 1]
    while len(session.reads) > READ_MEMORY:
        del session.reads[next(iter(session.reads))]


# ----------------------------------------------------------------------- decide


def decide(
    event: Event,
    session: SessionState,
    run: Run | None,
    progress: tuple[float, str],
    cfg: Config,
) -> Decision:
    """Judge one event against the rules. Call ``observe`` first."""
    allow_paths = [run.report] if run is not None and run.report else []
    if run is not None and run.status == "ended":
        # Checked before the deadline path, so an ended run is never revived
        # into wrapping up, even one ended by ``agent-ops end`` before it.
        return Decision("end", reason="The run has ended.")
    past = run is not None and event.now >= run.deadline
    ending = past and cfg.mode("deadline") == "enforce"
    held = None if ending else _held(event, session, run, allow_paths)
    if held is not None:
        return held
    if event.kind == "owner-prompt":
        return Decision("allow")  # the rules are judged again on the next call
    if ending and run is not None:
        return _verdict([_deadline(event, run)], cfg, allow_paths)
    fired = _loop_rules(event, session)
    if run is None:
        fired += _undeclared_rules(event, session, cfg)
    else:
        fired += _declared_rules(event, session, run, progress)
        if past:
            fired.append(_deadline(event, run))
    reread = _reread(event, session, cfg)
    if reread is not None:
        fired.append(reread)
    return _verdict(fired, cfg, allow_paths)


def plan_gate(call: PlanCall) -> Decision:
    """The approval gate: until the plan holds, only ``docs/`` and
    ``.superpowers/`` may change and nothing may be committed. The agent-ops
    stores are never written by a tool call, approved or not."""
    if call.store:
        return Decision("deny", reason=STORE_REASON)
    if not call.held:
        return Decision("allow")
    if call.commit or any(not t.startswith(HELD_PREFIXES) for t in call.targets):
        return Decision("deny", reason=call.held)
    return Decision("allow")


def record(
    decision: Decision, session: SessionState, run: Run | None, now: float
) -> None:
    """Keep a decision's effect on the session and the run.

    ``now`` is the time a pause is recorded as starting.
    """
    if decision.action == "pause":
        session.paused_reason = decision.reason
        session.paused_at = now
        session.pause_blocked = False
        if run is not None:
            run.status = "paused"
    elif run is not None and decision.action == "wrap-up":
        session.paused_reason = None
        session.paused_at = None
        run.status = "wrapping-up"
    elif run is not None and decision.action == "end":
        session.paused_reason = None
        session.paused_at = None
        run.status = "ended"


def _held(
    event: Event, session: SessionState, run: Run | None, allow_paths: list[str]
) -> Decision | None:
    """The decision for a paused or ended run, or None when it is running.

    ``decide`` skips this past the deadline when the deadline rule is
    enforced. The hook never calls ``decide`` while a run is paused, so in
    the hook a paused run stays paused until the owner resumes or ends it.
    """
    if run is not None and run.status == "ended":
        return Decision("end", reason="The run has ended.")
    reason = session.paused_reason
    if reason is None and run is not None and run.status == "paused":
        reason = "The run is paused."
    if reason is None or event.kind in ("turn-end", "result"):
        return None if reason is None else Decision("allow", reason=reason)
    if event.is_read and not event.is_write:
        return Decision("allow", reason=reason, allow_paths=allow_paths)
    if event.is_write and event.path:
        target = os.path.normpath(Path(event.cwd) / event.path)
        if target in {os.path.normpath(p) for p in allow_paths}:
            return Decision("allow", reason=reason, allow_paths=allow_paths)
    return Decision("pause", reason=reason, allow_paths=allow_paths)


def _loop_rules(event: Event, session: SessionState) -> list[_Fired]:
    if not event.outcome:
        return []  # judged once a call has run, on its own agent's history
    calls = session.recent_calls.get(event.agent_id, [])
    fired: list[_Fired] = []
    last = calls[-REPEAT_CALLS:]
    if len(last) == REPEAT_CALLS and len(set(last)) == 1:
        fired.append(
            _Fired(
                "repeat-call",
                "pause",
                f"The same call ran {REPEAT_CALLS} times in a row.",
            )
        )
    cycle = calls[-CALL_MEMORY:]
    if (
        len(cycle) == CALL_MEMORY
        and cycle[0] != cycle[1]
        and all(call == cycle[i % 2] for i, call in enumerate(cycle))
    ):
        fired.append(
            _Fired(
                "ping-pong",
                "pause",
                f"Two calls alternated for {PING_PONG_CYCLES} cycles.",
            )
        )
    return fired


def _undeclared_rules(event: Event, session: SessionState, cfg: Config) -> list[_Fired]:
    now = event.now
    fired: list[_Fired] = []
    seen = session.first_seen if session.first_seen is not None else now
    start = max(session.last_owner_prompt or 0.0, seen)
    if now - start > cfg.undeclared_idle_minutes * 60:
        reason = f"No owner prompt for {cfg.undeclared_idle_minutes} minutes."
        fired.append(_Fired("undeclared-idle", "pause", reason))
    if event.kind == "subagent" and session.agents > cfg.undeclared_max_agents:
        reason = (
            f"This session started {session.agents} subagents, "
            f"over the limit of {cfg.undeclared_max_agents}."
        )
        fired.append(_Fired("undeclared-agents", "pause", reason))
    return fired


def _declared_rules(
    event: Event, session: SessionState, run: Run, progress: tuple[float, str]
) -> list[_Fired]:
    now = event.now
    fired: list[_Fired] = []
    wake = (session.last_wake or 0.0) if run.source == "loop" else 0.0
    start = max(
        run.created,
        session.last_progress or 0.0,
        session.last_owner_prompt or 0.0,
        min(progress[0], now),
        wake,
    )
    if now - start > run.stuck_minutes * 60:
        reason = f"No progress for {run.stuck_minutes} minutes."
        fired.append(_Fired("no-progress", "pause", reason))
    if event.kind == "gate":
        fired += _gate_rules(event, session, run)
    if event.kind == "turn-end" and session.turns_without_tool >= NO_TOOL_TURNS:
        reason = f"{NO_TOOL_TURNS} turns in a row ended without a tool call."
        fired.append(_Fired("no-tool-turns", "pause", reason))
    if event.kind == "subagent":
        if session.agents_since_progress > run.agents_per_item:
            reason = (
                f"{session.agents_since_progress} subagents started since the last "
                f"progress, over the limit of {run.agents_per_item}."
            )
            fired.append(_Fired("agents-per-item", "pause", reason))
        if run.agents > run.max_agents:
            reason = f"The run started {run.agents} subagents, over its limit of {run.max_agents}."
            fired.append(_Fired("max-agents", "pause", reason))
    return fired


def _gate_rules(event: Event, session: SessionState, run: Run) -> list[_Fired]:
    fired: list[_Fired] = []
    if len(session.gate_signatures) >= GATE_REPEATS:
        reason = f"The same gate failure came back {GATE_REPEATS} times in a row."
        fired.append(_Fired("gate-repeat", "pause", reason))
    repeated = _repeated_defect(event, session)
    if repeated is not None:
        fired.append(repeated)
    if _busiest_gate(run, event.now) > run.gate_runs_per_hour:
        reason = (
            f"A gate ran more than {run.gate_runs_per_hour} times in an hour "
            "in one repo."
        )
        fired.append(_Fired("gate-rate", "pause", reason))
    return fired


def _repeated_defect(event: Event, session: SessionState) -> _Fired | None:
    """The defect this gate run just updated, if it hit ``DEFECT_ATTEMPTS``."""
    from agent_ops.signature import defect

    key, _ = defect(event.gate or "gate", event.repo, event.output_tail)
    entry = session.defects.get(key)
    if entry is None or int(entry[1]) < DEFECT_ATTEMPTS:
        return None
    reason = (
        f"Defect {key} failed the same way after {entry[1]} repair attempts "
        f"of gate {event.gate or 'gate'}."
    )
    return _Fired("defect-repeat", "pause", reason)


def _deadline(event: Event, run: Run) -> _Fired:
    started = run.wrap_started if run.wrap_started is not None else event.now
    if event.now - started >= WRAP_UP_SECONDS:
        reason = "The deadline passed 15 minutes ago, so the run ends."
        return _Fired("deadline", "end", reason)
    reason = "The deadline has passed; write the report within 15 minutes."
    return _Fired("deadline", "wrap-up", reason)


def _busiest_gate(run: Run, now: float) -> int:
    counts = [
        sum(1 for t in stamps if now - t < GATE_WINDOW_SECONDS)
        for stamps in run.gate_times.values()
    ]
    return max(counts, default=0)


def _reread(event: Event, session: SessionState, cfg: Config) -> _Fired | None:
    if not event.full_read or event.total_lines < cfg.reread_min_lines:
        return None
    entry = session.reads.get(event.path)
    if entry is None or entry[0] != event.mtime or entry[1] < cfg.reread_count:
        return None
    reason = f"{event.path} was read in full {round(entry[1])} times without changing."
    return _Fired("reread", "pause", reason)


def _verdict(fired: list[_Fired], cfg: Config, allow_paths: list[str]) -> Decision:
    enforced = [f for f in fired if cfg.mode(f.rule) == "enforce"]
    would = [f.rule for f in fired if cfg.mode(f.rule) == "observe"]
    if not enforced:
        reason = next((f.reason for f in fired if f.rule in would), "")
        return Decision("allow", would=list(would), reason=reason)
    strongest = max(enforced, key=lambda f: _STRENGTH[f.action])
    paths = allow_paths if strongest.action != "end" else []
    return Decision(
        strongest.action, would=list(would), reason=strongest.reason, allow_paths=paths
    )
