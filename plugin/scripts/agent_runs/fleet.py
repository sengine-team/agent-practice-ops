"""Watch and wind down a parallel run: ``status``, ``drain`` and ``drain_report``.

``status`` is the one-screen view of a run with units: each unit's state,
the live claims with their age, collisions, merges, the budget used and the
last progress. A unit is ``todo``, ``claimed`` (a live claim), ``done``,
``blocked`` or ``merged`` (a ``merged`` ledger entry whose commit is on the
integration branch, ``integration.merged_units``).

``drain`` sets the run to ``draining``. The hook then answers each worker's
next call with ``DRAIN_TEXT`` (see ``scope_gate.drain_reply``); a new claim or
spawn is refused. After the grace period, ``drain_report`` lists the sessions
that still hold claims and sends each one a WalkyTalky message through
``collie``. It never closes a pane: it prints the ``herdr pane close``
command for the owner to run.
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_runs import claims, collide, integration, ledger, units
from agent_runs.commands import CommandResult, make_runner
from agent_runs.declare import DEFAULT_DRAIN_GRACE_S, describe
from agent_runs.jsontypes import JsonObject, is_list
from agent_runs.ledger import BLOCKED, MERGED
from agent_runs.runs import load_run, load_session, locked_run, log_event

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from agent_runs.claims import Claim
    from agent_runs.commands import Runner
    from agent_runs.declare import Run

DRAIN_TEXT = (
    "Commit your work as WIP on your branch, run `agent-runs release`, then stop."
    " Run each as its own command."
)
WALKY_SUBJECT = "Run draining: release your claim"
PANE_CLOSE = "herdr pane close"
WAKE_HINT = "Re-run with --wake to type it into the session."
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


def clock(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")


def _hhmm(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).strftime("%H:%M")


def age(seconds: float) -> str:
    """A short age, such as ``45s``, ``4m`` or ``2h05m``."""
    whole = max(0, round(seconds))
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m"
    return f"{whole // 3600}h{whole % 3600 // 60:02d}m"


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _folder(run: Run) -> Path | None:
    if run.units_repo is None:
        return None
    return units.units_dir(Path(run.units_repo), run.id)


# -------------------------------------------------------------------- status


def run_lines(run: Run) -> list[str]:
    """The lines every run's status starts with (plan 2)."""
    reasons: list[str] = []
    for session_id in run.sessions:
        session = load_session(session_id)
        if session is not None and session.paused_reason:
            reasons.append(session.paused_reason)
    status = run.status
    if reasons:
        status = f"{status} ({'; '.join(dict.fromkeys(reasons))})"
    return [
        describe(run),
        f"Status: {status}",
        f"Source: {run.source}. Sessions: {len(run.sessions)}. "
        f"Agents: {run.agents} of {run.max_agents}.",
        f"Report: {run.report}",
    ]


def plan_line(repo: Path, run_id: str) -> str:
    state = units.plan_state(repo, run_id)
    if state.approval is not None and not state.held:
        return f"Plan: approved {clock(state.approval.time)}."
    return f"Plan: {state.held}"


def _latest_outcomes(entries: Sequence[ledger.Entry]) -> dict[str, ledger.Entry]:
    """Each unit's latest ``merged``, ``blocked``, or ``consult-block`` entry."""
    found: dict[str, ledger.Entry] = {}
    for entry in entries:
        unit = entry.fields.get("unit")
        if entry.kind in (MERGED, BLOCKED, "consult-block") and isinstance(unit, str):
            found[unit] = entry
    return found


def _state(unit: units.Unit, live: Mapping[str, Claim], merged: Collection[str]) -> str:
    if unit.id in merged:
        return MERGED
    if unit.status == "done":
        return "done"
    if unit.status == "blocked":
        return BLOCKED
    return "claimed" if unit.id in live else "todo"


def _unit_note(
    unit: units.Unit,
    state: str,
    live: Mapping[str, Claim],
    outcomes: Mapping[str, ledger.Entry],
    finished: Collection[str],
    now: float,
) -> str:
    notes: list[str] = []
    if unit.skeleton:
        notes.append("skeleton")
    outcome = outcomes.get(unit.id)
    if state == "claimed":
        held = live[unit.id]
        notes.append(
            f"session {held.holder[:8]}, renewed {age(now - held.renewed)} ago"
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
        waiting = [need for need in unit.depends_on if need not in finished]
        if waiting:
            notes.append(f"waits for {', '.join(waiting)}")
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
    lines = ["Units:"]
    for unit in plan.units.units:
        state = _state(unit, live, merged)
        note = _unit_note(unit, state, live, outcomes, done_deps, now)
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
    return f"Last progress: {age(now - max(stamps))} ago."


def _drain_line(run: Run, now: float) -> str:
    if run.draining_since is None:
        return "Draining."
    ends = run.draining_since + run.drain_grace_s
    when = (
        f"grace ends {_hhmm(ends)}"
        if now < ends
        else f"grace is over; run `agent-runs drain --report {run.id}`"
    )
    return f"Draining since {_hhmm(run.draining_since)}: {when}."


def status(run_id: str, *, now: float | None = None) -> str:
    """The one-screen status of a run, as text; empty when there is no run."""
    run = load_run(run_id)
    if run is None:
        return ""
    moment = time.time() if now is None else now
    lines = run_lines(run)
    if run.units_repo is None:
        return "\n".join(lines)
    repo = Path(run.units_repo)
    lines.append(plan_line(repo, run.id))
    if run.status == "draining":
        lines.append(_drain_line(run, moment))
    state = units.plan_state(repo, run.id)
    entries = ledger.read(folder) if (folder := _folder(run)) is not None else []
    held = {c.unit: c for c in claims.live_claims(repo, run.id, moment)}
    outcomes = _latest_outcomes(entries)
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
    """What ``agent-runs drain`` tells the owner."""
    head = "is already draining" if result.already else "is draining"
    return [
        f"Run {run_id} {head}. Each worker's next tool call is told: {DRAIN_TEXT}",
        f"New claims and spawns are refused. Grace ends {clock(result.ends)}.",
        f"After that, list the sessions still holding claims and message them "
        f"with: agent-runs drain --report {run_id}",
    ]


def find_collie(home: Path | None = None) -> Runner | None:
    """A runner for ``collie`` on ``PATH`` or in ``~/.local/bin``, else None."""
    if shutil.which("collie") is not None:
        return make_runner("collie")
    fallback = (home or Path.home()) / ".local" / "bin" / "collie"
    if fallback.is_file():
        return make_runner(str(fallback))
    return None


def _rows(done: CommandResult) -> list[JsonObject] | None:
    """The rows of ``collie walky who --json``; None when unreadable."""
    if done.returncode != 0:
        return None
    try:
        raw: object = json.loads(done.stdout, object_pairs_hook=JsonObject)
    except ValueError:
        return None
    items: object = raw
    if isinstance(raw, JsonObject):
        items = next((v for v in raw.values() if is_list(v)), None)
    if not is_list(items):
        return None
    return [row for row in items if isinstance(row, JsonObject)]


def wake_address(collie: Runner, repo: str | None) -> str | None:
    """First WalkyTalky address matching ``repo`` cwd, else first peer."""
    rows = _rows(collie(["walky", "who", "--json"])) or []
    addrs = [a for r in rows if (a := _text(r.get("address")))]
    matched = [
        a
        for r in rows
        if repo and _text(r.get("cwd")) == repo and (a := _text(r.get("address")))
    ]
    return (matched or addrs or [None])[0]


def _address_of(rows: Sequence[JsonObject], pane: str) -> str | None:
    """The address of the row whose pane is ``pane``; an address reads
    ``<member>/<pane>#<token>``."""
    for row in rows:
        address = _text(row.get("address"))
        named = address.partition("/")[2].partition("#")[0] or address.partition("#")[0]
        if address and pane in (
            named,
            _text(row.get("pane")),
            _text(row.get("pane_id")),
        ):
            return address
    return None


def _panes(entries: Sequence[ledger.Entry]) -> dict[str, str]:
    """The herdr pane of each unit's latest ``spawn`` entry."""
    found: dict[str, str] = {}
    for entry in entries:
        unit, pane = _text(entry.fields.get("unit")), _text(entry.fields.get("pane"))
        if entry.kind == "spawn" and unit and pane:
            found[unit] = pane
    return found


def walky_text(run_id: str) -> str:
    return f"Run {run_id} is draining. {DRAIN_TEXT}"


def _tell(
    held: Claim,
    pane: str | None,
    rows: Sequence[JsonObject] | None,
    collie: Runner | None,
    run_id: str,
    now: float,
    wake: bool,
) -> list[str]:
    head = (
        f"Unit {held.unit}: session {held.holder[:8]}, "
        f"last renewed {age(now - held.renewed)} ago"
    )
    if pane is None:
        return [f"{head}. No herdr pane is recorded for it, so it is unreachable."]
    close = f"  The owner may close it with: {PANE_CLOSE} {pane}"
    address = _address_of(rows, pane) if rows is not None else None
    if collie is None or address is None:
        why = (
            "collie was not found"
            if collie is None
            else "no WalkyTalky address has that pane"
        )
        return [f"{head}. Unreachable: {why}.", close]
    return _send_walky(head, close, address, collie, _Notice(run_id, wake))


@dataclass(frozen=True)
class _Notice:
    """What a drain message says and how it is sent."""

    run_id: str
    wake: bool


def _send_walky(
    head: str, close: str, address: str, collie: Runner, notice: _Notice
) -> list[str]:
    """Message one session through collie and say what came back."""
    run_id, wake = notice.run_id, notice.wake
    argv = ["walky", "send", address]
    if wake:
        argv.append("--wake")
    sent = collie([*argv, "--subject", WALKY_SUBJECT, walky_text(run_id)])
    if sent.returncode != 0:
        detail = (sent.stderr or sent.stdout).strip().splitlines()
        return [
            f"{head}. Not sent to {address}: {detail[0] if detail else sent.returncode}.",
            close,
        ]
    receipt = "; ".join(
        part for part in (ln.strip() for ln in sent.stdout.splitlines()) if part
    )
    said = f"Messaged {address}: {receipt or 'collie printed no receipt'}."
    lowered = receipt.lower()
    if not wake and ("inbox" in lowered or "not typed" in lowered):
        said = f"{said} {WAKE_HINT}"
    return [f"{head}. {said}", close]


def drain_report(
    run_id: str,
    *,
    now: float | None = None,
    collie: Runner | None = None,
    wake: bool = False,
) -> list[str]:
    """After the grace period, the sessions still holding claims, each sent a
    WalkyTalky message. Lines for the owner; the tool closes nothing.

    ``collie`` replaces the real binary, for tests. Running it twice sends
    each holder a second message. Collie leaves a message for a resting
    session in its inbox unless ``wake`` is set, which passes ``--wake``.
    """
    run = load_run(run_id)
    if run is None or run.units_repo is None:
        return [f"No run {run_id} with units."]
    if run.status != "draining" or run.draining_since is None:
        return [
            f"Run {run_id} is not draining. Start it with: agent-runs drain {run_id}"
        ]
    moment = time.time() if now is None else now
    ends = run.draining_since + run.drain_grace_s
    if moment < ends:
        return [
            f"Run {run_id}: the grace period has {age(ends - moment)} left. "
            "Nothing is sent before it ends."
        ]
    repo = Path(run.units_repo)
    holding = claims.live_claims(repo, run_id, moment)
    if not holding:
        return [f"Run {run_id}: no session holds a claim. The drain is complete."]
    folder = _folder(run)
    panes = _panes(ledger.read(folder)) if folder is not None else {}
    runner = collie if collie is not None else find_collie()
    rows = _rows(runner(["walky", "who", "--json"])) if runner is not None else None
    lines = [f"Run {run_id}: {len(holding)} session(s) still hold claims."]
    for held in holding:
        lines.extend(
            _tell(held, panes.get(held.unit), rows, runner, run_id, moment, wake)
        )
    log_event("drain-report", run=run_id, holders=[c.holder for c in holding])
    return lines
