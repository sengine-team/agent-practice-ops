"""Verify decision sources and reconcile brief lifecycles with the owner queue."""

from __future__ import annotations

import hashlib
import json
from itertools import chain
from typing import TYPE_CHECKING

from agent_ops import briefs, decision_scan, divisions
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner

EXPIRED_MONITOR_SCOPE = "expired-monitor"
LOCAL_CLOSE_SCOPES = frozenset({EXPIRED_MONITOR_SCOPE, "dead-tmp-clean"})


def owner_answered(key: str, evidence: str, class_id: str) -> bool:
    """Verify a cited ruling or an answered decision for this class."""
    state = divisions.state_path()
    rows = divisions.read_json_list(state / "decisions.json")
    history = divisions.read_json_lines(state / "archive" / "decisions.jsonl")
    for row in chain(rows, history):
        stamp = row.get("approval")
        answer_class = field(stamp, "class") if isinstance(stamp, JsonObject) else ""
        direct = row.get("id") in (key, evidence) and answer_class in ("", class_id)
        ruling = (row.get("ruling_evidence"), answer_class)
        owner = isinstance(stamp, JsonObject) and stamp.get("tier") == "owner"
        cited = owner and ruling == (evidence, class_id)
        if (direct or cited) and field(row, "answer").strip():
            return True
    return False


def open_briefs() -> dict[str, JsonObject]:
    """Project open division decision briefs into the queue's question format."""
    return {
        item.id: JsonObject(
            id=item.id,
            source="brief",
            pane="",
            kind="question",
            division=item.division,
            repo=item.repo,
            title=item.title,
            summary=item.summary,
            seen=item.created,
        )
        for item in reversed(briefs.list_briefs())
        if item.severity == "decision"
    }


def source_is_current(row: JsonObject) -> bool:
    return row.get("source") != "brief" or field(row, "id") in open_briefs()


def current_source_refusal(row: JsonObject) -> str:
    if not source_is_current(row):
        return "The source brief is no longer open at decision severity."
    return ""


def verified_dialog_id(
    key: str, rows: Sequence[JsonObject], run: Runner, now: float, *, explain: bool
) -> str | None:
    row = next(
        (row for row in rows if key in (row.get("id"), row.get("revision_id"))), None
    )
    if row is None:
        return None
    scan = decision_scan.collect(
        run, divisions.load_divisions(), now=now, only=field(row, "pane")
    )
    revision = field(row, "revision_id") or key
    if scan is None and explain:
        msg = f"Herdr inventory unavailable while verifying dialog revision {key}."
        raise ValueError(msg)
    if scan is not None and any(dialog.id == revision for dialog in scan.dialogs):
        return field(row, "id")
    return None


def source_refusal(key: str) -> str:
    if not key.startswith("b-"):
        return f"Dialog revision {key} is no longer current."
    if any(
        item.id == key and item.severity == "blocker" for item in briefs.list_briefs()
    ):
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
        source = current.pop(field(row, "id"), None)
        if source is None:
            if row.get("cleared") is None:
                row.update(cleared=now, active=False)
        elif _awaits_review(row):
            row.update(source)
    rows.extend(current.values())


def review_key(row: JsonObject) -> str:
    return f"decision:{field(row, 'id')}:review"


def review_revisions(
    rows: list[JsonObject], *, previously_notified: bool = False
) -> dict[str, str]:
    """Fingerprint each open, unqualified brief from its source fields."""
    return {
        field(row, "id"): hashlib.sha256(
            json.dumps(
                [
                    row.get(key)
                    for key in ("division", "repo", "title", "summary", "seen")
                ]
            ).encode()
        ).hexdigest()
        for row in rows
        if _awaits_review(row)
        and (not previously_notified or row.get("notified") == review_key(row))
    }


def close_completed(row: JsonObject, now: float) -> None:
    local = row.get("local_disposition")
    carve_out = (
        isinstance(local, JsonObject) and local.get("scope") in LOCAL_CLOSE_SCOPES
    )
    if (
        row.get("source") == "brief"
        and (row.get("acknowledged") is not None or carve_out)
        and row.get("cleared") is None
    ):
        _ = briefs.resolve_brief(field(row, "id"), now=now)
        row.update(cleared=now, active=False)
