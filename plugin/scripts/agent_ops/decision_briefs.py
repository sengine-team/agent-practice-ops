"""Verify decision sources and reconcile brief lifecycles with the owner queue."""

from __future__ import annotations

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
            and all(
                row.get(k) is None
                for k in ("cleared", "answer", "local_disposition", "provenance")
            )
            and row.get("notified") != f"decision:{field(row, 'id')}:review"
        ),
        None,
    )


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
