"""Park a qualified owner question by desk and restore it on reopen."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import TYPE_CHECKING

from agent_ops import (
    decision_briefs,
    decision_queue,
    decision_records,
    decision_scan,
    divisions,
)
from agent_ops.decision_dialog import field

if TYPE_CHECKING:
    import argparse

    from agent_ops.commands import Runner


def _desk_name(query: str) -> str:
    found = divisions.find_division(query, divisions.load_divisions())
    if found is None:
        raise ValueError(f"Unknown desk {query!r}.")
    return found.name


def table(key: str, desk: str, now: float) -> str:
    """Park a qualified owner question so another question can take the slot."""
    name = _desk_name(desk)
    path = decision_records.path_for_decisions()
    with divisions.file_lock(path):
        rows = decision_records.list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if row is None:
            raise ValueError(f"No decision record {key}.")
        if row.get("tabled") is not None:
            held = field(row, "tabled_desk")
            if held == name:
                return f"Question {key} is already tabled under {name}."
            raise ValueError(f"Question {key} is tabled under {held}.")
        refusal = (
            decision_records.question_refusal(row)
            or decision_records.answer_gate_refusal(row.get("provenance"))
            or decision_briefs.current_source_refusal(row)
        )
        if refusal:
            raise ValueError(refusal)
        owner = field(row, "division")
        if owner and owner != name:
            raise ValueError(f"Question {key} belongs to desk {owner}.")
        row.update(tabled=now, tabled_desk=name, active=False)
        divisions.write_json_list(path, rows)
    return f"Tabled {key} under {name}."


def reopen(desk: str) -> str:
    """Return every question tabled under one desk to the owner queue."""
    name = _desk_name(desk)
    path = decision_records.path_for_decisions()
    with divisions.file_lock(path):
        rows = decision_records.list_decisions()
        restored = 0
        for row in rows:
            if row.get("tabled") is not None and field(row, "tabled_desk") == name:
                _ = row.pop("tabled", None)
                _ = row.pop("tabled_desk", None)
                restored += 1
        divisions.write_json_list(path, rows)
    return f"Reopened {restored} tabled question(s) under {name}."


def scan_json(now: float, run: Runner) -> str:
    scan = decision_scan.collect(run, divisions.load_divisions(), now=now)
    sources = decision_briefs.open_briefs()
    if scan is None and not sources:
        msg = "Herdr inventory unavailable."
        raise ValueError(msg)
    dialogs = [asdict(d) for d in scan.dialogs] if scan is not None else []
    return json.dumps([*dialogs, *sources.values()], indent=2)


def next_json() -> str:
    cur = decision_queue.active(decision_records.list_decisions())
    shown = cur if cur and decision_briefs.source_is_current(cur) else None
    return json.dumps(shown, indent=2)


def run_command(
    args: argparse.Namespace,
    now: float,
    desk_refusal: str,
    verified_id: str | None,
) -> str:
    if desk_refusal:
        raise ValueError(desk_refusal)
    if str(args.decisions_command) == "reopen":
        message = reopen(str(args.desk))
    elif not verified_id:
        raise ValueError(decision_briefs.source_refusal(str(args.id)))
    else:
        message = table(verified_id, str(args.desk), now)
    decision_queue.promote()
    return message
