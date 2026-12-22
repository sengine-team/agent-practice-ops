"""Read-only reconciliation of decision briefs and possible withdrawal evidence."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

from agent_ops import (
    briefs,
    decision_authority,
    decision_duplicates,
    decision_records,
    divisions,
)
from agent_ops import decision_dashboard_receipts as ledgers
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject


class _Sources:
    def __init__(self, division: str) -> None:
        self.records: defaultdict[str, list[JsonObject]] = defaultdict(list)
        self.refs: defaultdict[str, list[JsonObject]] = defaultdict(list)
        if not division or "/" in division:
            return
        for item in ledgers.strict_rows(briefs.briefs_dir() / f"{division}.json"):
            self.records[field(item, "id")].append(item)
            if item.get("severity") == "info":
                for key in set(
                    re.findall(r"(?<![\w-])b-[\w-]+", field(item, "summary"))
                ):
                    self.refs[key].append(item)

    def inspect(self, row: JsonObject) -> tuple[str, list[str]]:
        key = field(row, "id")
        records = self.records[key]
        if len(records) != 1:
            return "missing-or-ambiguous-source", []
        prior = records[0]
        if prior.get("severity") != "decision" or prior.get("resolved") is not None:
            return "source-no-longer-open", []
        if row.get("seen") != prior.get("created") or any(
            row.get(k) != prior.get(k) for k in ("division", "title", "summary", "repo")
        ):
            return "source-changed", []
        refs: list[str] = []
        for item in self.refs[key]:
            source_id = field(item, "id")
            if not source_id or len(self.records[source_id]) != 1:
                continue
            try:
                _ = decision_authority.withdrawal_revision(row, prior, item)
            except ValueError:
                continue
            refs.append(source_id)
        if not refs:
            return "unresolved", []
        if row.get("active") is not False or decision_records.question_refusal(row):
            return "review-only", sorted(refs)
        return "review-evidence", sorted(refs)


def _inspect(
    row: JsonObject, desk: str, sources: dict[str, _Sources]
) -> tuple[str, list[str]]:
    try:
        decision_authority.check_disposition(row)
    except ValueError:
        return "protected", []
    if desk not in sources:
        sources[desk] = _Sources(desk)
    return sources[desk].inspect(row)


def _render(items: list[JsonObject], json_out: bool) -> str:
    if json_out:
        totals = Counter(field(r, "status") for r in items)
        return json.dumps({"counts": totals, "items": items}, sort_keys=True)
    lines = [
        f"{len(items)} decision briefs. Review citations before using withdraw --preview."
    ]
    for r in items:
        line = f"{r['id']} {r['division']} {r['status']}"
        if r["evidence"]:
            line += f" evidence={r['evidence']}"
        if r["duplicate_of"]:
            line += f" duplicate of {r['duplicate_of']}"
        lines.append(line)
    return "\n".join(lines)


def report(division: str | None, *, json_out: bool) -> str:
    """Index each source once. An exact citation still needs human review."""
    state = divisions.state_path()
    rows = ledgers.current_rows()
    archived = {
        field(r, "id")
        for r in ledgers.strict_rows(state / "archive" / "decisions.jsonl")
    }
    held = {
        field(r, "key")
        for r in ledgers.strict_rows(state / "merge-holds.json")
        if r.get("released") is None
    }
    copies = decision_duplicates.duplicates(rows, decision_records.eligible)
    counts = Counter(field(r, "id") for r in rows)
    sources: dict[str, _Sources] = {}
    items: list[JsonObject] = []
    for row in rows:
        key, desk = field(row, "id"), field(row, "division")
        if division and desk != division:
            continue
        if row.get("source") != "brief" or row.get("cleared") is not None:
            continue
        evidence: list[str] = []
        if not key or counts[key] != 1 or key in archived:
            status = "conflicting-id"
        elif key in held:
            status = "held"
        else:
            status, evidence = _inspect(row, desk, sources)
        items.append(
            JsonObject(
                id=key,
                division=desk,
                status=status,
                evidence=evidence,
                duplicate_of=copies.get(key),
            )
        )
    return _render(items, json_out)
