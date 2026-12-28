"""Decision withdrawal."""

from __future__ import annotations

import hashlib
import json
import re
from itertools import chain
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    decision_records,
    divisions,
    owner_direct,
)
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    import argparse


def owner_answered(key: str, evidence: str, class_id: str) -> bool:
    """Verify a cited ruling or an answered decision for this class."""
    state = divisions.state_path()
    rows = divisions.read_json_list(state / "decisions.json")
    history = divisions.read_json_lines(state / "archive" / "decisions.jsonl")
    for row in chain(rows, history):
        if not field(row, "answer").strip():
            continue
        raw = row.get("approval")
        stamp = raw if isinstance(raw, JsonObject) else JsonObject()
        answer_class = field(stamp, "class")
        direct = row.get("id") in (key, evidence) and answer_class in ("", class_id)
        cited = stamp.get("tier") == "owner" and (
            row.get("ruling_evidence"),
            answer_class,
        ) == (evidence, class_id)
        if direct or cited:
            return True
    return False


def current_decision(rows: list[JsonObject], key: str) -> JsonObject | None:
    archive = decision_records.strict_rows(
        divisions.state_path() / "archive" / "decisions.jsonl"
    )
    if any(r.get("id") == key for r in archive):
        raise ValueError("Decision already archived")
    matches = [row for row in rows if row.get("id") == key]
    if len(matches) > 1:
        raise ValueError("Duplicate decision ID")
    if not matches:
        return None
    row = matches[0]
    check_disposition(row)
    return row


def check_disposition(row: JsonObject) -> None:
    protected = (
        "approval",
        "answer",
        "answered",
        "cleared",
        "withdrawal",
        "route_receipt",
        "delivered",
        "acknowledged",
        "local_disposition",
        "tabled",
        "dashboard_receipts",
    )
    if (
        row.get("active")
        or row.get("source") != "brief"
        or any(row.get(k) is not None for k in protected)
    ):
        raise ValueError(
            "Active, routed or disposed decision cannot be closed or withdrawn"
        )


def unique(records: list[JsonObject], key: str) -> JsonObject:
    matches = [r for r in records if r.get("id") == key]
    if len(matches) != 1:
        raise ValueError(f"Expected one source record for {key}")
    return matches[0]


def withdrawal_revision(row: JsonObject, prior: JsonObject, source: JsonObject) -> str:
    item, evidence = briefs.brief_from_json(prior), briefs.brief_from_json(source)
    reason = "Require an open decision and newer same-division info citing its exact ID"
    if not item or item.severity != "decision" or prior.get("resolved") is not None:
        raise ValueError(reason)
    if (
        not evidence
        or evidence.severity != "info"
        or evidence.created <= item.created
        or evidence.division != item.division
        or source.get("merged_into")
        or not re.search(rf"(?<![\w-]){re.escape(item.id)}(?![\w-])", evidence.summary)
    ):
        raise ValueError(reason)
    if row.get("seen") != item.created or any(
        row.get(k) != prior.get(k) for k in ("division", "title", "summary", "repo")
    ):
        raise ValueError("Decision source changed")
    payload = json.dumps([row, prior, source], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def withdraw(
    args: argparse.Namespace,
    now: float,
    direction: owner_direct.OwnerDirection | None = None,
) -> str:
    """Retire an obsolete inactive brief without granting or answering it."""
    key, source_id = str(args.id), str(args.superseded_by)
    path = decision_records.path_for_decisions()
    with divisions.file_lock(path):
        rows = decision_records.current_rows()
        row = current_decision(rows, key)
        if (
            not row
            or decision_records.question_refusal(row)
            or row.get("active") is not False
        ):
            raise ValueError("Expected one inactive, unanswered decision")
        division = field(row, "division")
        if not division or "/" in division:
            raise ValueError("Invalid decision division")
        store = briefs.briefs_dir() / f"{division}.json"
        with divisions.file_lock(store):
            records = decision_records.strict_rows(store)
            prior, source = unique(records, key), unique(records, source_id)
            revision = withdrawal_revision(row, prior, source)
            holds = decision_records.strict_rows(path.parent / "merge-holds.json")
            if any(h.get("key") == key and h.get("released") is None for h in holds):
                raise ValueError("The decision is held")
            if args.preview:
                return json.dumps(
                    {
                        "expected": revision,
                        "decision": row,
                        "prior": prior,
                        "source": source,
                    }
                )
            if args.expected != revision:
                raise ValueError(
                    "Decision or superseding evidence changed; preview again"
                )
            receipt = JsonObject(
                by="oversee",
                at=now,
                revision=revision,
                prior=prior.copy(),
                source=source,
            )
            owner_direct.attribute(receipt, direction)
            before = row.copy()
            row.update(withdrawal=receipt, cleared=now)
            divisions.write_json_list(path, rows)
            prior["resolved"] = now
            try:
                divisions.write_json_list(store, records)
            except OSError:
                row.clear()
                row.update(before)
                divisions.write_json_list(path, rows)
                raise
    return f"Withdrew {key} using {source_id} without approval."
