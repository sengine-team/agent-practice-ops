"""Persist observed dialogs and route decisions through the division handoff queue."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

from agent_ops import decision_routes, decision_scan, divisions, handoffs, wake
from agent_ops.commands import make_runner
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.decision_scan import Snapshot

_DESK_NOTE = (
    "Run `agent-ops decisions next`. If null, continue with handoffs. Otherwise inspect "
    "the visible dialog and run `agent-ops decisions verify ID`. Follow the oversee "
    "decision workflow and consult the owning division's durable record before asking. "
    "Cite exact prior rulings with `--evidence` and keep their original scope. Ask open "
    "questions with the native question tool and wait for the owner in this turn. "
    "Record the reply with `agent-ops decisions answer ID ANSWER`, adding "
    "`--knowledge REFERENCE` for reusable rulings. If canceled or interrupted, leave "
    "the ID pending. The tick routes the answer and selects the next question."
)


def _path() -> Path:
    return divisions.state_path() / "decisions.json"


def list_decisions() -> list[JsonObject]:
    return divisions.read_json_list(_path())


def active(rows: list[JsonObject]) -> JsonObject | None:
    return next(
        (
            row
            for row in rows
            if row.get("active") is True and row.get("answer") is None
        ),
        None,
    )


def record_answer(
    key: str, answer: str, *, evidence: str = "", knowledge: str = "", now: float
) -> bool:
    """Record one owner reply, or an exact prior ruling with its evidence."""
    if not answer.strip():
        return False
    path = _path()
    with divisions.file_lock(path):
        rows = list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if row is None or row.get("kind") != "question":
            return False
        if row.get("answer") is not None:
            return row.get("answer") == answer and (
                not knowledge or row.get("division_knowledge") == knowledge
            )
        if row.get("active") is not True and not evidence.strip():
            return False
        row.update(answer=answer, answered=now, ruling_evidence=evidence)
        row["division_knowledge"] = knowledge
        divisions.write_json_list(path, rows)
    return True


def _observe(rows: list[JsonObject], scan: Snapshot, now: float) -> None:
    known = {field(row, "id"): row for row in rows}
    visible = {dialog.id for dialog in scan.dialogs}
    for row in rows:
        if (
            field(row, "pane") in scan.observed
            and field(row, "id") not in visible
            and row.get("cleared") is None
        ):
            row.update(cleared=now, active=False)
    for dialog in scan.dialogs:
        row = known.get(dialog.id)
        if row is None:
            rows.append(JsonObject(**asdict(dialog), seen=now))
        elif row.get("cleared") is not None:
            row.update(cleared=None, reappeared=now)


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
    pending = active(rows)
    if pending is None:
        pending = next(
            (
                row
                for row in rows
                if row.get("kind") == "question"
                and row.get("cleared") is None
                and row.get("answer") is None
            ),
            None,
        )
        if pending is not None:
            pending["active"] = True
    return pending


def tick(now: float) -> bool:
    """Collect, reconcile routes, and keep the desk on the same unanswered ID."""
    path = _path()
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
