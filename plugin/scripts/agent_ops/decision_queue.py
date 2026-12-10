"""Persist observed dialogs and route decisions through the division handoff queue."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

from agent_ops import decision_routes, decision_scan, divisions, handoffs, wake
from agent_ops.commands import make_runner
from agent_ops.decision_dialog import field
from agent_ops.decision_records import eligible, list_decisions, path_for_decisions
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.decision_scan import Snapshot

_DESK_NOTE = (
    "Run `agent-ops decisions next`. If null, continue with handoffs. Otherwise inspect "
    "the visible dialog and run `agent-ops decisions verify ID`. Follow the oversee "
    "decision workflow and recheck the recorded gate and scope before asking. "
    "Cite exact prior rulings with `--evidence` and keep their original scope. Ask open "
    "questions with the native question tool and wait for the owner in this turn. "
    "Record the reply with `agent-ops decisions answer ID ANSWER`, adding "
    "`--knowledge REFERENCE` for reusable rulings. If canceled or interrupted, leave "
    "the ID pending. The tick routes the answer and selects the next question."
)


def active(rows: list[JsonObject]) -> JsonObject | None:
    return next(
        (row for row in rows if row.get("active") is True and eligible(row)),
        None,
    )


def _observe(rows: list[JsonObject], scan: Snapshot, now: float) -> None:
    known = {field(row, "id"): row for row in rows}
    known.update((field(row, "revision_id"), row) for row in rows)
    # After a dialog clears, matching text alone cannot carry a prior ruling forward.
    questions = {
        key: row
        for row in rows
        if row.get("cleared") is None and (key := field(row, "semantic_key"))
    }
    visible: set[str] = set()
    for dialog in scan.dialogs:
        row = questions.get(dialog.semantic_key) or known.get(dialog.id)
        if row is None:
            row = JsonObject(**asdict(dialog), seen=now)
            rows.append(row)
        elif row.get("cleared") is not None:
            row.update(cleared=None, reappeared=now)
        if dialog.semantic_key:
            row.update(semantic_key=dialog.semantic_key, revision_id=dialog.id)
        visible.add(field(row, "id"))
    for row in rows:
        if (
            field(row, "pane") in scan.observed
            and field(row, "id") not in visible
            and row.get("cleared") is None
        ):
            row.update(cleared=now, active=False)


def _notify(answer: JsonObject, desk: JsonObject, run: Runner, path: Path) -> None:
    name = field(desk, "name")
    if not name or desk.get("agent_status") not in ("idle", "done"):
        return
    generation = repr(
        (
            name,
            desk.get("pane_id"),
            desk.get("agent_session"),
            desk.get("completion_seq"),
        )
    )
    if answer.get("notified") == generation:
        return
    result = wake.wake_agent(
        name,
        _DESK_NOTE,
        wake_if_sleeping=False,
        opts=wake.WakeOptions(
            state_dir=path.parent, herdr=run, prompt_slot="decisions"
        ),
    )
    if result.outcome == "prompted":
        answer["notified"] = generation


def _select(rows: list[JsonObject]) -> JsonObject | None:
    for row in rows:
        if row.get("active") is True and not eligible(row):
            row["active"] = False
    pending = active(rows)
    if pending is None:
        pending = next((row for row in rows if eligible(row)), None)
        if pending is not None:
            pending["active"] = True
    return pending


def tick(now: float) -> bool:
    """Collect, reconcile routes, and keep the desk on the same unanswered ID."""
    path = path_for_decisions()
    config = divisions.load_divisions()
    run = make_runner("herdr", seconds=0.75)
    with divisions.file_lock(path):
        rows = list_decisions()
        scan = decision_scan.collect(run, config, now=now)
        if scan is not None:
            _observe(rows, scan, now)
            divisions.write_json_list(path, rows)
        receipts = {item.id: item for item in handoffs.list_handoffs(include_done=True)}
        for row in rows:
            decision_routes.route_dialog(row, receipts, now)
            if scan is not None:
                decision_routes.recover(row, scan, config, now)
                decision_routes.stale(row, now)
        pending = _select(rows)
        divisions.write_json_list(path, rows)
        if scan is not None and pending is not None:
            _notify(pending, scan.desk, run, path)
            divisions.write_json_list(path, rows)
    return scan is not None
