"""Observe decision briefs and reconcile their lifecycle with the owner queue."""

from __future__ import annotations

from itertools import chain

from agent_ops import briefs, divisions
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

EXPIRED_MONITOR_SCOPE = "expired-monitor"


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


def observe(rows: list[JsonObject], now: float) -> None:
    current = open_briefs()
    for row in rows:
        if (
            row.get("source") == "brief"
            and current.pop(field(row, "id"), None) is None
            and row.get("cleared") is None
        ):
            row.update(cleared=now, active=False)
    rows.extend(current.values())


def review_candidate(rows: list[JsonObject]) -> JsonObject | None:
    return next(
        (
            row
            for row in rows
            if row.get("source") == "brief"
            and row.get("cleared") is None
            and row.get("answer") is None
            and row.get("local_disposition") is None
        ),
        None,
    )


def close_completed(row: JsonObject, now: float) -> None:
    local = row.get("local_disposition")
    monitor = (
        isinstance(local, JsonObject) and local.get("scope") == EXPIRED_MONITOR_SCOPE
    )
    if (
        row.get("source") == "brief"
        and (row.get("acknowledged") is not None or monitor)
        and row.get("cleared") is None
    ):
        _ = briefs.resolve_brief(field(row, "id"), now=now)
        row.update(cleared=now, active=False)
