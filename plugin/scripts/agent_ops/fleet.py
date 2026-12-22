"""Watch and wind down a parallel run: ``status``, ``drain`` and ``drain_report``.

``status`` is the one-screen view of a run with units: each unit's state,
the live claims with their age, collisions, merges, the budget used and the
last progress. A unit is ``todo``, ``claimed`` (a live claim), ``done``,
``blocked`` or ``merged`` (a ``merged`` ledger entry whose commit is on the
integration branch, ``integration.merged_units``).

``drain`` sets the run to ``draining``. The hook then answers each worker's
next call with ``DRAIN_TEXT`` (see ``scope_gate.drain_reply``); a new claim or
spawn is refused. After the grace period, ``drain_report`` lists the sessions
that still hold claims and queues a notice in each holder's inbox. It never closes a pane: it prints the ``herdr pane close``
command for the owner to run.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    claims,
    collide,
    integration,
    ledger,
    summary,
    summary_format,
    units,
)
from agent_ops import (
    wake as messaging,
)
from agent_ops.declare import DEFAULT_DRAIN_GRACE_S
from agent_ops.ledger import BLOCKED, MERGED
from agent_ops.runs import load_run, load_session, locked_run, log_event

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from agent_ops.claims import Claim
    from agent_ops.declare import Run

DRAIN_TEXT = (
    "Commit your work as WIP on your branch, run `agent-ops release`, then stop."
    " Run each as its own command."
)
PANE_CLOSE = "herdr pane close"
MAX_LISTED = 3  # collision lines shown before "and N more"


class FleetError(RuntimeError):
    """A drain or report that cannot go ahead; the text says why."""


@dataclass(frozen=True)
class Drain:
    """A run's drain: when it began and how long workers have."""

    since: float
    grace_s: float
    already: bool  # the run was draining before this call

    @property
    def ends(self) -> float:
        return self.since + self.grace_s


# ------------------------------------------------------------------ helpers


def _hhmm(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).strftime("%H:%M")


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _folder(run: Run) -> Path | None:
    if run.units_repo is None:
        return None
    return units.units_dir(Path(run.units_repo), run.id)


# -------------------------------------------------------------------- status


def run_lines(run: Run, *, now: float | None = None) -> list[str]:
    """The lines every run's status starts with (title, project, timing, blockers)."""
    moment = time.time() if now is None else now
    return summary_format.format_status_header(run, moment)


def plan_line(repo: Path, run_id: str) -> str:
    state = units.plan_state(repo, run_id)
    if state.approval is not None and not state.held:
        return f"Plan: approved {summary.clock_label(state.approval.time)}."
    return f"Plan: {state.held}"


def _state(unit: units.Unit, live: Mapping[str, Claim], merged: Collection[str]) -> str:
    if unit.id in merged:
        return MERGED
    if unit.status == "done":
        return "done"
    if unit.status == "blocked":
        return BLOCKED
    return "claimed" if unit.id in live else "todo"


def _todo_notes(
    unit: units.Unit,
    finished: Collection[str],
    open_skeletons: Sequence[units.Unit],
) -> list[str]:
    notes: list[str] = []
    waiting = [need for need in unit.depends_on if need not in finished]
    if waiting:
        notes.append(f"waits for {', '.join(waiting)}")
    if not unit.skeleton and open_skeletons:
        blocked = [u.id for u in open_skeletons if u.status == BLOCKED]
        pending = [u.id for u in open_skeletons if u.status != BLOCKED]
        if blocked:
            prefix = "blocked skeleton: " if waiting else "waits for blocked skeleton "
            notes.append(f"{prefix}{', '.join(blocked)}")
        if pending:
            prefix = "skeleton: " if (waiting or blocked) else "waits for skeleton "
            notes.append(f"{prefix}{', '.join(pending)}")
    return notes


def _unit_note(
    unit: units.Unit,
    state: str,
    live: Mapping[str, Claim],
    outcomes: Mapping[str, ledger.Entry],
    now: float,
    todo_notes: Sequence[str],
) -> str:
    notes: list[str] = ["skeleton"] if unit.skeleton else []
    outcome = outcomes.get(unit.id)
    if state == "claimed":
        held = live[unit.id]
        notes.append(
            f"session {held.holder[:8]}, renewed {summary.age_label(now - held.renewed)} ago"
        )
    elif state == BLOCKED and outcome is not None:
        notes.append(
            _text(outcome.fields.get("text"))
            or _text(outcome.fields.get("reason"))
            or "blocked"
        )
    elif state == MERGED and outcome is not None:
        notes.append(_text(outcome.fields.get("commit"))[:7])
    elif state == "todo":
        notes.extend(todo_notes)
    return f" ({'; '.join(notes)})" if notes else ""


def _unit_lines(
    plan: units.PlanState,
    live: Mapping[str, Claim],
    outcomes: Mapping[str, ledger.Entry],
    merged: frozenset[str],
    now: float,
) -> list[str]:
    assert plan.units is not None
    done_deps = units.satisfied_deps(plan.units, merged, plan.done)
    open_skels = [u for u in plan.units.units if u.skeleton and u.id not in done_deps]
    lines = ["Units:"]
    for unit in plan.units.units:
        state = _state(unit, live, merged)
        todo = _todo_notes(unit, done_deps, open_skels) if state == "todo" else ()
        note = _unit_note(unit, state, live, outcomes, now, todo)
        lines.append(f"  {unit.id:<14} {state:<8} {unit.title}{note}")
    return lines


def _collision_lines(entries: Sequence[ledger.Entry]) -> list[str]:
    found = [
        f"  {branch} vs {other}: {', '.join(paths)}"
        for (branch, other), paths in collide.latest(entries).items()
        if paths
    ]
    if not found:
        return ["Collisions: none."]
    more = len(found) - MAX_LISTED
    shown = found[:MAX_LISTED] + ([f"  and {more} more"] if more > 0 else [])
    return ["Collisions:", *shown]


def _progress_line(run: Run, now: float) -> str:
    stamps: list[float] = []
    for session_id in run.sessions:
        session = load_session(session_id)
        if session is not None and session.last_progress is not None:
            stamps.append(session.last_progress)
    if not stamps:
        return "Last progress: none yet."
    return f"Last progress: {summary.age_label(now - max(stamps))} ago."


def _drain_line(run: Run, now: float) -> str:
    if run.draining_since is None:
        return "Draining."
    ends = run.draining_since + run.drain_grace_s
    when = (
        f"grace ends {_hhmm(ends)}"
        if now < ends
        else f"grace is over; run `agent-ops drain --report {run.id}`"
    )
    return f"Draining since {_hhmm(run.draining_since)}: {when}."


def status(run_id: str, *, now: float | None = None) -> str:
    """The one-screen status of a run, as text; empty when there is no run."""
    run = load_run(run_id)
    if run is None:
        return ""
    return format_status(run, time.time() if now is None else now)


def format_status(run: Run, moment: float) -> str:
    """Render the selected run using its loaded record."""
    if run.units_repo is None:
        return "\n".join(run_lines(run, now=moment))
    lines = summary_format.format_status_header(run, moment, include_blockers=False)
    repo = Path(run.units_repo)
    lines.append(plan_line(repo, run.id))
    if run.status == "draining":
        lines.append(_drain_line(run, moment))
    state = units.plan_state(repo, run.id)
    entries = ledger.read(folder) if (folder := _folder(run)) is not None else []
    held = {c.unit: c for c in claims.live_claims(repo, run.id, moment)}
    outcomes = summary.latest_outcomes(entries)
    if state.units is not None:
        merged = integration.merged_units(repo, run.id)
        lines.extend(_unit_lines(state, held, outcomes, merged, moment))
        writable = [
            u
            for u in state.units.units
            if u.mode not in ("consult", "research", "review")
        ]
        count = sum(1 for unit in writable if unit.id in merged)
        total = len(writable)
        integrator = run.integrator_session or "none yet"
        lines.append(f"Merged: {count} of {total}. Integrator: {integrator[:8]}.")
    lines.append(summary_format.format_blockers_line(run, moment))
    lines.extend(_collision_lines(entries))
    lines.append(_progress_line(run, moment))
    return "\n".join(lines)


# --------------------------------------------------------------------- drain


def drain(
    run_id: str, grace_s: float = DEFAULT_DRAIN_GRACE_S, *, now: float | None = None
) -> Drain:
    """Set a running run to ``draining``; raises ``FleetError`` when it cannot.

    A run that is already draining keeps its first start time and grace.
    """
    moment = time.time() if now is None else now
    if grace_s < 0:
        raise FleetError("the grace period cannot be negative.")
    with locked_run(run_id) as run:
        if run is None:
            raise FleetError(f"No readable record for run {run_id}.")
        if run.units_repo is None:
            raise FleetError(
                f"Run {run_id} has no units, so it has no workers to drain."
            )
        if run.status == "draining" and run.draining_since is not None:
            return Drain(run.draining_since, run.drain_grace_s, already=True)
        if run.status != "running":
            raise FleetError(
                f"Run {run_id} is {run.status}. Only a running run drains: its "
                "other states already stop new work."
            )
        run.status = "draining"
        run.draining_since = moment
        run.drain_grace_s = grace_s
    log_event("drain", run=run_id, grace_s=grace_s, by="owner")
    return Drain(moment, grace_s, already=False)


def drain_lines(result: Drain, run_id: str) -> list[str]:
    """What ``agent-ops drain`` tells the owner."""
    head = "is already draining" if result.already else "is draining"
    return [
        f"Run {run_id} {head}. Each worker's next tool call is told: {DRAIN_TEXT}",
        f"New claims and spawns are refused. Grace ends {summary.clock_label(result.ends)}.",
        f"After that, list the sessions still holding claims and message them "
        f"with: agent-ops drain --report {run_id}",
    ]


def _panes(entries: Sequence[ledger.Entry]) -> dict[str, str]:
    """The herdr pane of each unit's latest ``spawn`` entry."""
    found: dict[str, str] = {}
    for entry in entries:
        unit, pane = _text(entry.fields.get("unit")), _text(entry.fields.get("pane"))
        if entry.kind == "spawn" and unit and pane:
            found[unit] = pane
    return found


def _tell(held: Claim, pane: str | None, run_id: str, now: float) -> list[str]:
    if held.machine != "main":
        return [
            f"Unit {held.unit}: {held.machine} attempt {held.holder} exit unconfirmed. Retaining the claim until main reconciles the remote workspace."
        ]
    head = f"Unit {held.unit}: session {held.holder[:8]}, last renewed {summary.age_label(now - held.renewed)} ago"
    if not pane:
        return [f"{head}. No Herdr pane recorded; cannot message worker."]
    result = messaging.send_worker_message(
        pane,
        "Drain run commit work",
        f"Run {run_id} is draining. {DRAIN_TEXT}",
        messaging.WakeOptions(key=f"drain:{run_id}:{held.unit}", now=now),
    )
    status = (
        "Queued in worker message receipt"
        if result.outcome == "queued"
        else result.detail
    )
    return [f"{head}. {status}.", f"  The owner may close it with: {PANE_CLOSE} {pane}"]


def drain_report(
    run_id: str, *, now: float | None = None, wake: bool = False
) -> list[str]:
    """Queue one drain notice for each holder after the grace period."""
    run = load_run(run_id)
    if run is None or run.units_repo is None:
        return [f"No run {run_id} with units."]
    if run.status != "draining" or run.draining_since is None:
        return [
            f"Run {run_id} is not draining. Start it with: agent-ops drain {run_id}"
        ]
    moment = time.time() if now is None else now
    ends = run.draining_since + run.drain_grace_s
    if moment < ends:
        return [
            f"Run {run_id}: the grace period has {summary.age_label(ends - moment)} left. "
            "Nothing is sent before it ends."
        ]
    repo = Path(run.units_repo)
    holding = claims.live_claims(repo, run_id, moment)
    if not holding:
        return [f"Run {run_id}: no session holds a claim. The drain is complete."]
    folder = _folder(run)
    panes = _panes(ledger.read(folder)) if folder is not None else {}
    lines = [f"Run {run_id}: {len(holding)} session(s) still hold claims."]
    for held in holding:
        lines.extend(_tell(held, panes.get(held.unit), run_id, moment))
    log_event("drain-report", run=run_id, holders=[c.holder for c in holding])
    return lines
