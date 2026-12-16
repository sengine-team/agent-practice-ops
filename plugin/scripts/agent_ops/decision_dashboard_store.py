"""Native decision ledger adapter for interactive dashboard actions."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_ops import (
    briefs,
    decision_briefs,
    decision_choices,
    decision_dashboard_receipts,
    divisions,
)
from agent_ops import decision_records as dr
from agent_ops.commands import make_runner
from agent_ops.decision_answer_record import record_answer
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

type DecisionState = Literal["active", "closed", "ineligible"]


@dataclass(frozen=True)
class DashboardChoice:
    id: str
    label: str


@dataclass(frozen=True)
class DashboardDecisionTarget:
    revision: str
    state: DecisionState
    choices: tuple[DashboardChoice, ...]
    detail: JsonObject


class DecisionSourceChanged(RuntimeError):
    """The durable decision row no longer identifies its live source."""


DecisionSourceUnavailable = decision_dashboard_receipts.DecisionSourceUnavailable


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _choices(row: JsonObject) -> tuple[DashboardChoice, ...]:
    return tuple(
        DashboardChoice(choice_id, label)
        for choice_id, label in decision_choices.current(row)
    )


def _source(row: JsonObject, brief: briefs.Brief | None = None) -> JsonObject:
    source = JsonObject(
        id=_text(row.get("id")),
        source=_text(row.get("source")),
        kind=_text(row.get("kind")),
        division=_text(row.get("division")),
        repo=_text(row.get("repo")),
        question=_text(row.get("question")),
        title=_text(row.get("title")),
        summary=_text(row.get("summary")),
        active=row.get("active") is True,
        provenance=row.get("provenance"),
        local_disposition=row.get("local_disposition"),
        choices=[choice.__dict__ for choice in _choices(row)],
    )
    if brief is not None:
        source.update(
            division=brief.division,
            repo=brief.repo,
            title=brief.title,
            summary=brief.summary,
        )
    return source


def _revision(source: JsonObject) -> str:
    value = json.dumps(source, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(value.encode("ascii")).hexdigest()


class DecisionStore:
    """Lock, revalidate, and atomically update decision actions and receipts."""

    def __init__(self) -> None:
        self._rows: list[JsonObject] | None = None
        self._row: JsonObject | None = None

    def decision_lock(self):
        return divisions.file_lock(dr.path_for_decisions())

    def find_receipt(
        self, request_id: str
    ) -> tuple[JsonObject, decision_dashboard_receipts.RouteState] | None:
        return decision_dashboard_receipts.find(request_id)

    @contextmanager
    def decision_source(
        self, target_id: str
    ) -> Generator[DashboardDecisionTarget | None]:
        rows = decision_dashboard_receipts.current_rows()
        row = next((item for item in rows if item.get("id") == target_id), None)
        if row is None:
            yield None
            return
        self._rows, self._row = rows, row
        try:
            if row.get("source") == "brief":
                with self._brief_source(row) as target:
                    yield target
            else:
                self._check_dialog(row)
                yield self._target(row)
        finally:
            self._rows, self._row = None, None

    @contextmanager
    def _brief_source(self, row: JsonObject) -> Generator[DashboardDecisionTarget]:
        division = _text(row.get("division")).replace("/", "_").strip() or "general"
        path = briefs.briefs_dir() / f"{division}.json"
        with divisions.file_lock(path):
            live = next(
                (
                    brief
                    for item in divisions.read_json_list(path)
                    if (brief := briefs.brief_from_json(item)) is not None
                    if brief.id == row.get("id")
                    and brief.severity == "decision"
                    and brief.resolved is None
                ),
                None,
            )
            if live is None:
                raise DecisionSourceChanged("The decision brief is no longer open")
            if _source(row) != _source(row, live):
                raise DecisionSourceChanged("The decision brief changed")
            yield self._target(row, live)

    def _check_dialog(self, row: JsonObject) -> None:
        key = _text(row.get("id"))
        try:
            verified = decision_briefs.verified_dialog_id(
                key,
                [row],
                make_runner("herdr", seconds=0.75),
                datetime.now(UTC).timestamp(),
                explain=True,
            )
        except ValueError as exc:
            if "unavailable" in str(exc):
                raise DecisionSourceUnavailable(str(exc)) from exc
            raise DecisionSourceChanged(str(exc)) from exc
        if verified != key:
            raise DecisionSourceChanged("The dialog revision changed")

    def _target(
        self, row: JsonObject, brief: briefs.Brief | None = None
    ) -> DashboardDecisionTarget:
        source = _source(row, brief)
        state: DecisionState = (
            "closed"
            if row.get("answer") is not None or row.get("cleared") is not None
            else "active"
            if row.get("active") is True
            and not dr.question_refusal(row)
            and not dr.answer_gate_refusal(row.get("provenance"))
            and not decision_choices.stale(row)
            else "ineligible"
        )
        question = _text(source["question"]) or _text(source["title"])
        summary = _text(source["summary"])
        if source["source"] == "brief" and summary and summary != question:
            question = f"{question}\n\n{summary}"
        gate = dr.gate_disposition(row.get("provenance"))
        return DashboardDecisionTarget(
            _revision(source),
            state,
            _choices(row),
            JsonObject(
                id=source["id"],
                question=question,
                title=source["title"],
                division=source["division"],
                repo=Path(_text(source["repo"])).name,
                choices=[
                    {"id": choice.id, "label": choice.label} for choice in _choices(row)
                ],
                **({"gate": gate} if gate else {}),
            ),
        )

    def save_answer(self, answer: str, receipt: Mapping[str, object]) -> None:
        if self._rows is None or self._row is None:
            raise RuntimeError("save_answer requires an active decision source")
        at = decision_dashboard_receipts.append(self._row, receipt)
        record_answer(self._row, answer, at)
        divisions.write_json_list(dr.path_for_decisions(), self._rows)
