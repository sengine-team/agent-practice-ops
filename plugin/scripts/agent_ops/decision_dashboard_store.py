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
    decision_briefs,
    decision_choices,
    decision_dashboard_receipts,
    divisions_io,
)
from agent_ops import decision_records as dr
from agent_ops.commands import make_runner
from agent_ops.decision_answer_record import (
    Ruling,
    dashboard_disposition,
    record_answer,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence
    from contextlib import AbstractContextManager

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


DecisionSourceUnavailable = dr.DecisionSourceUnavailable


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _choices(row: JsonObject) -> tuple[DashboardChoice, ...]:
    return tuple(
        DashboardChoice(choice_id, label)
        for choice_id, label in decision_choices.current(row)
    )


def _source(row: JsonObject) -> JsonObject:
    dispositions = row.get("dashboard_dispositions")
    return JsonObject(
        id=_text(row.get("id")),
        source=_text(row.get("source")),
        kind=_text(row.get("kind")),
        division=_text(row.get("division")),
        repo=_text(row.get("repo")),
        question=_text(row.get("question")),
        title=_text(row.get("title")),
        summary=_text(row.get("summary")),
        revision_id=row.get("revision_id"),
        pane=row.get("pane"),
        seen=row.get("seen"),
        tabled=row.get("tabled"),
        table_revision=row.get("table_revision"),
        cleared=row.get("cleared"),
        answered=row.get("answered"),
        dashboard_dispositions=tuple(dispositions)
        if isinstance(dispositions, JsonObject)
        else (),
        provenance=row.get("provenance"),
        local_disposition=row.get("local_disposition"),
        choices=[choice.__dict__ for choice in _choices(row)],
    )


def _state(row: JsonObject, duplicates: Mapping[str, str]) -> DecisionState:
    if any(row.get(key) is not None for key in ("answer", "cleared", "tabled")):
        return "closed"
    return (
        "active"
        if dr.dashboard_eligible(row, duplicates) and not decision_choices.stale(row)
        else "ineligible"
    )


class DecisionStore:
    """Lock, revalidate, and atomically update decision actions and receipts."""

    def __init__(self) -> None:
        self._rows: list[JsonObject] | None = None
        self._row: JsonObject | None = None

    def decision_lock(self) -> AbstractContextManager[None]:
        return divisions_io.file_lock(dr.path_for_decisions())

    def find_receipt(
        self, request_id: str
    ) -> tuple[JsonObject, decision_dashboard_receipts.RouteState] | None:
        return decision_dashboard_receipts.find(request_id)

    @contextmanager
    def decision_source(
        self, target_id: str
    ) -> Generator[DashboardDecisionTarget | None]:
        rows = dr.current_rows()
        matches = [item for item in rows if item.get("id") == target_id]
        if not matches:
            yield None
            return
        if len(matches) != 1:
            raise DecisionSourceChanged("The decision ID is ambiguous")
        row = matches[0]
        self._rows, self._row = rows, row
        try:
            state = _state(row, {})
            if state != "active":
                yield self._target(row, state)
            elif row.get("source") == "brief":
                with self._brief_source(row, rows) as target:
                    yield target
            else:
                self._check_dialog(row)
                yield self._target(row, state)
        finally:
            self._rows, self._row = None, None

    @contextmanager
    def _brief_source(
        self, row: JsonObject, rows: Sequence[JsonObject]
    ) -> Generator[DashboardDecisionTarget]:
        with decision_briefs.locked_live_brief(row) as sources:
            source = sources.get(_text(row.get("id")))
            if source is None or not decision_briefs.matches_reviewed_brief(
                row, source
            ):
                raise DecisionSourceChanged("The decision brief is no longer current")
            duplicates = decision_briefs.live_duplicate_ids(rows, sources)
            state = _state(row, duplicates)
            row["seen"] = source["seen"]
            yield self._target(row, state)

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

    def _target(self, row: JsonObject, state: DecisionState) -> DashboardDecisionTarget:
        source = _source(row)
        question = _text(source["question"]) or _text(source["title"])
        summary = _text(source["summary"])
        if source["source"] == "brief" and summary and summary != question:
            question = f"{question}\n\n{summary}"
        gate = dr.gate_disposition(row.get("provenance"))
        provenance = row.get("provenance")
        context = (
            {
                key: provenance[key]
                for key in ("source", "action", "consequence", "recommendation")
            }
            if dr.has_provenance(provenance)
            else {}
        )
        canonical = json.dumps(
            source, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
        return DashboardDecisionTarget(
            hashlib.sha256(canonical.encode("ascii")).hexdigest(),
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
                **context,
            ),
        )

    def save_answer(self, answer: str, receipt: Mapping[str, object]) -> None:
        if self._rows is None or self._row is None:
            raise RuntimeError("save_answer requires an active decision source")
        at, body = decision_dashboard_receipts.append(self._row, receipt)
        for field in ("delivered", "acknowledged"):
            _ = self._row.pop(field, None)
        if prior_route := self._row.pop("route_receipt", None):
            self._row["inspection_route_receipt"] = prior_route
        ruling = Ruling(evidence=f"Dashboard action {body['request_id']}")
        record_answer(self._row, answer, at, ruling)
        self._row.update(
            active=False,
            dashboard_answer_actor="owner",
            dashboard_answer_request=body.get("request_id"),
        )
        divisions_io.write_json_list(dr.path_for_decisions(), self._rows)

    def save_disposition(
        self,
        receipt: Mapping[str, object],
        *,
        reason: str,
        revision: str,
    ) -> None:
        if self._rows is None or self._row is None:
            raise RuntimeError("save_disposition requires an active decision source")
        at, body = decision_dashboard_receipts.append(self._row, receipt)
        action = JsonObject(
            request_id=body.get("request_id"),
            action_kind=body.get("kind"),
            receipt=body,
            reason=reason,
            actor="owner",
            source_revision=revision,
            revision_id=_text(self._row.get("revision_id"))
            or _text(self._row.get("id")),
        )
        dashboard_disposition(self._row, action, now=at)
        divisions_io.write_json_list(dr.path_for_decisions(), self._rows)
