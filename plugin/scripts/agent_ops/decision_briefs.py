"""Verify decision sources and reconcile brief lifecycles with the owner queue."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from agent_ops import briefs, decision_scan, divisions
from agent_ops.decision_dialog import field
from agent_ops.decision_records import (
    DecisionSourceUnavailable,
    decision_duplicates,
    strict_rows,
)
from agent_ops.decision_withdrawal import owner_answered as owner_answered
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Mapping, Sequence

    from agent_ops.commands import Runner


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


def awaits_review(row: JsonObject) -> bool:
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
            if awaits_review(row):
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
    from agent_ops.decision_review_receipt import review_revisions as fingerprints

    return fingerprints(rows, previously_notified=previously_notified, held=held)


def brief_source(brief: briefs.Brief) -> JsonObject:
    """Project the fields bound by a reviewed decision brief."""
    return JsonObject(
        division=brief.division,
        repo=brief.repo,
        title=brief.title,
        summary=brief.summary,
        seen=brief.created,
    )


def matches_reviewed_brief(row: JsonObject, current: JsonObject | None) -> bool:
    if current is None:
        return False
    keys = ("division", "repo", "title", "summary")
    source = tuple(field(row, key) for key in keys)
    reviewed = tuple(field(current, key) for key in keys)
    return source == reviewed and row.get("seen") in (None, current.get("seen"))


def live_duplicate_ids(
    rows: Sequence[JsonObject], sources: Mapping[str, JsonObject]
) -> dict[str, str]:
    return decision_duplicates(
        [
            row
            for row in rows
            if row.get("answer") is not None
            or matches_reviewed_brief(row, sources.get(field(row, "id")))
        ]
    )


@contextmanager
def locked_live_brief(row: JsonObject) -> Generator[dict[str, JsonObject]]:
    """Read normalized open sources in the verified division under its brief lock."""
    division = field(row, "division").replace("/", "_").strip() or "general"
    path = briefs.briefs_dir() / f"{division}.json"
    with divisions.file_lock(path):
        current: dict[str, JsonObject] = {}
        for raw in strict_rows(path):
            brief = briefs.brief_from_json(raw)
            if brief is None:
                raise DecisionSourceUnavailable("The brief ledger is corrupt")
            if brief.severity == "decision" and brief.resolved is None:
                if brief.id in current:
                    raise DecisionSourceUnavailable(
                        "The brief ledger has duplicate IDs"
                    )
                current[brief.id] = brief_source(brief)
        yield current
