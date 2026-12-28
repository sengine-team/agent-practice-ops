"""Build action drafts from live details and submit with receipt recovery."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

from agent_ops import dashboard_tui_state as model
from agent_ops.dashboard_tui_transport import DashboardError

if TYPE_CHECKING:
    from agent_ops.dashboard_tui_transport import DashboardClient


_FIELDS = {
    "decision.answer": "reply",
    "decision.close": "reason",
    "decision.defer": "reason",
    "hold.add": "reason",
    "hold.release": "note",
}


def draft_for(
    detail: model.JsonMap, kind: str | None = None
) -> model.ActionDraft | None:
    values = _draft_values(detail, kind)
    if values is None:
        return None
    item, target, revision, selected, field = values
    if field == "reply":
        return _answer_draft(item, selected, target, revision)
    return model.ActionDraft(selected, target, revision, field)


def _draft_values(
    detail: model.JsonMap, kind: str | None
) -> tuple[model.JsonMap, str, str, str, str] | None:
    item = model.mapping(detail.get("item"))
    revision, target = detail.get("revision"), item.get("id")
    if not isinstance(revision, str) or not isinstance(target, str):
        return None
    available = _available_actions(detail.get("allowed_actions"))
    selected = kind or (available[0] if available else None)
    if selected is None or selected not in available:
        return None
    if (field := _FIELDS.get(selected)) is None:
        return None
    return item, target, revision, selected, field


def _available_actions(value: object) -> list[str]:
    if not model.is_list(value):
        return []
    return [item for item in value if isinstance(item, str) and item in _FIELDS]


def _answer_draft(
    item: model.JsonMap, kind: str, target: str, revision: str
) -> model.ActionDraft:
    choices = item.get("choices")
    if model.is_list(choices) and choices:
        choice_id = model.mapping(choices[0]).get("id")
        if isinstance(choice_id, str) and choice_id:
            return model.ActionDraft(kind, target, revision, "choice_id", choice_id)
    return model.ActionDraft(kind, target, revision, "reply")


def next_draft(
    detail: model.JsonMap, current: model.ActionDraft
) -> model.ActionDraft | None:
    """Select the next server-authorized action before it is submitted."""
    available = _available_actions(detail.get("allowed_actions"))
    if current.kind not in available:
        return draft_for(detail)
    return draft_for(
        detail, available[(available.index(current.kind) + 1) % len(available)]
    )


def toggle_answer_input(
    detail: model.JsonMap, current: model.ActionDraft
) -> model.ActionDraft | None:
    """Switch an unsubmitted answer between an attested choice and a free reply."""
    if current.kind != "decision.answer":
        return None
    choices = model.mapping(detail.get("item")).get("choices")
    if not model.is_list(choices) or not choices:
        return None
    if current.field == "choice_id":
        return model.ActionDraft(
            current.kind, current.target_id, current.revision, "reply"
        )
    choice_id = model.mapping(choices[0]).get("id")
    if not isinstance(choice_id, str) or not choice_id:
        return None
    return model.ActionDraft(
        current.kind, current.target_id, current.revision, "choice_id", choice_id
    )


def submit(reader: DashboardClient, draft: model.ActionDraft) -> model.JsonMap:
    if (
        draft.attempted
        and (status := reader.lookup_action(draft.request_id)) is not None
    ):
        return model.mapping(status.get("receipt"))
    draft.attempted = True
    return reader.post(
        "/actions",
        model.JsonMap(
            request_id=draft.request_id,
            kind=draft.kind,
            target_id=draft.target_id,
            expected_revision=draft.revision,
            input=model.JsonMap({draft.field: draft.value}),
        ),
    )


def review_changed(
    reader: DashboardClient, route: str, draft: model.ActionDraft
) -> tuple[model.JsonMap, model.ActionDraft | None]:
    reply = reader.get(f"/{route}/{quote(draft.target_id, safe='')}")
    detail = model.mapping(reply.get("data"))
    replacement = draft_for(detail, draft.kind)
    if replacement is None:
        return detail, None
    if draft.field != "choice_id":
        replacement.field, replacement.value = draft.field, draft.value
    else:
        choices = model.mapping(detail.get("item")).get("choices")
        if model.is_list(choices) and any(
            model.mapping(choice).get("id") == draft.value for choice in choices
        ):
            replacement.value = draft.value
    return detail, replacement


def receipt_note(reader: DashboardClient, receipt: model.JsonMap) -> str:
    request = receipt.get("request_id")
    if not isinstance(request, str):
        return ""
    try:
        status = reader.lookup_action(request)
    except DashboardError:
        return f"Receipt {request}"
    routing = model.mapping(status).get("routing_status")
    return f"Receipt {request} · {routing}" if routing else f"Receipt {request}"
