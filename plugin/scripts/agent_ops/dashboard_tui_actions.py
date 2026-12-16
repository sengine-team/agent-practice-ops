"""Build action drafts from live details and submit with receipt recovery."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import dashboard_tui_state as model

if TYPE_CHECKING:
    from agent_ops.dashboard_tui_transport import DashboardClient


def draft_for(detail: model.JsonMap) -> model.ActionDraft | None:
    item = model.mapping(detail.get("item"))
    actions = detail.get("allowed_actions")
    revision, target = detail.get("revision"), item.get("id")
    if not isinstance(revision, str) or not isinstance(target, str):
        return None
    if (
        not model.is_list(actions)
        or not actions
        or not isinstance(kind := actions[0], str)
    ):
        return None
    fields = {"decision.answer": "reply", "hold.add": "reason", "hold.release": "note"}
    if (field := fields.get(kind)) is None:
        return None
    choices = item.get("choices")
    if field == "reply" and model.is_list(choices) and choices:
        choice_id = model.mapping(choices[0]).get("id")
        if isinstance(choice_id, str) and choice_id:
            return model.ActionDraft(kind, target, revision, "choice_id", choice_id)
    return model.ActionDraft(kind, target, revision, field)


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
