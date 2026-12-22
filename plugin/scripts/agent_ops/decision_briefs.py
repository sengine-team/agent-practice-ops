"""Verify decision sources and reconcile brief lifecycles with the owner queue."""

from __future__ import annotations

import hashlib
import json
from itertools import chain
from typing import TYPE_CHECKING

from agent_ops import briefs, decision_scan, divisions, sprawl_approvals
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from agent_ops.commands import Runner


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


def open_briefs() -> dict[str, JsonObject]:
    """Project open division decision briefs into the queue's question format."""
    return {
        b.id: JsonObject(
            id=b.id,
            source="brief",
            pane="",
            kind="question",
            division=b.division,
            repo=b.repo,
            title=b.title,
            summary=b.summary,
            seen=b.created,
        )
        for b in reversed(briefs.list_briefs())
        if b.severity == "decision"
    }


def source_is_current(row: JsonObject) -> bool:
    return row.get("source") != "brief" or field(row, "id") in open_briefs()


def current_source_refusal(row: JsonObject) -> str:
    msg = "The source brief is no longer open at decision severity."
    return "" if source_is_current(row) else msg


def verified_dialog_id(
    key: str, rows: Sequence[JsonObject], run: Runner, now: float, *, explain: bool
) -> str | None:
    row = next((r for r in rows if key in (r.get("id"), r.get("revision_id"))), None)
    if row is None:
        return None
    scan = decision_scan.collect(
        run, divisions.load_divisions(), now=now, only=field(row, "pane")
    )
    if scan is None:
        if explain:
            msg = f"Herdr inventory unavailable while verifying dialog revision {key}."
            raise ValueError(msg)
        return None
    revision = field(row, "revision_id") or key
    return field(row, "id") if any(d.id == revision for d in scan.dialogs) else None


def source_refusal(key: str) -> str:
    if not key.startswith("b-"):
        return f"Dialog revision {key} is no longer current."
    blocker = any(b.id == key and b.severity == "blocker" for b in briefs.list_briefs())
    if blocker:
        return f"{key} is an open blocker brief. Use `agent-ops decisions close`."
    return f"{key} is not an open decision-severity brief."


def _awaits_review(row: JsonObject) -> bool:
    return row.get("source") == "brief" and all(
        row.get(key) is None
        for key in ("cleared", "answer", "local_disposition", "provenance")
    )


def observe(rows: list[JsonObject], now: float) -> None:
    current = open_briefs()
    for row in rows:
        if row.get("source") != "brief":
            continue
        if (source := current.pop(field(row, "id"), None)) is not None:
            if _awaits_review(row):
                row.update(source)
        elif row.get("cleared") is None:
            row.update(cleared=now, active=False)
    rows.extend(current.values())


def review_key(row: JsonObject) -> str:
    return f"decision:{field(row, 'id')}:review"


def review_revisions(
    rows: list[JsonObject],
    *,
    previously_notified: bool = False,
    held: Collection[str] = (),
) -> dict[str, str]:
    """Fingerprint each open, unqualified brief the oversee desk should review."""
    candidates = [
        row
        for row in rows
        if _awaits_review(row)
        and field(row, "id") not in held
        and (not previously_notified or row.get("notified") == review_key(row))
    ]
    granted = sprawl_approvals.granted_decisions({field(r, "id") for r in candidates})
    keys = ("division", "repo", "title", "summary", "seen")
    return {
        bid: hashlib.sha256(json.dumps([row.get(k) for k in keys]).encode()).hexdigest()
        for row in candidates
        if (bid := field(row, "id")) not in granted
    }
