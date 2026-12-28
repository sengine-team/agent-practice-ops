from __future__ import annotations

import pytest
from agent_ops.dashboard_tui import DashboardError, DashboardTui
from agent_ops.dashboard_tui_actions import draft_for
from agent_ops.dashboard_tui_state import JsonMap, view_status
from agent_ops.dashboard_tui_transport import RevisionConflict


def test_confirmation_looks_up_and_reuses_its_request_id_after_delivery_failure():
    class Reader:
        def __init__(self) -> None:
            self.lookups: list[str] = []
            self.requests: list[tuple[str, JsonMap]] = []

        def get(self, path: str, filters: object = None) -> JsonMap:
            if path == "/decisions/b-1":
                return JsonMap(
                    data=JsonMap(
                        item=JsonMap(id="b-1"),
                        revision="rev-1",
                        allowed_actions=["decision.answer"],
                    )
                )
            return JsonMap(data=JsonMap(items=[]), sources=JsonMap())

        def lookup_action(self, request_id: str) -> JsonMap | None:
            self.lookups.append(request_id)
            return None

        def post(self, path: str, payload: JsonMap) -> JsonMap:
            self.requests.append((path, payload))
            if len(self.requests) == 1:
                raise DashboardError("dashboard is offline")
            return JsonMap()

    reader = Reader()
    tui = DashboardTui(reader)
    tui.state.detail = JsonMap(
        item=JsonMap(id="b-1"),
        revision="rev-1",
        allowed_actions=["decision.answer"],
    )
    tui.state.detail_route = "decisions"
    tui.state.focus = "detail"
    assert tui.handle_key(15, 120)
    assert tui.state.action is not None
    request_id = tui.state.action.request_id
    assert tui.handle_key(ord("y"), 120)
    assert tui.handle_key(19, 120)
    assert tui.state.action is not None
    assert tui.handle_key(ord("z"), 120)
    assert tui.handle_key(2, 120)
    assert tui.state.action is not None
    assert tui.handle_key(19, 120)
    assert tui.state.action is None
    assert tui.state.detail is None
    assert tui.state.detail_note == "Action recorded."
    assert reader.lookups == [request_id]
    first, second = (payload for _, payload in reader.requests)
    assert first == second
    assert first == {
        "request_id": request_id,
        "kind": "decision.answer",
        "target_id": "b-1",
        "expected_revision": "rev-1",
        "input": {"reply": "y"},
    }


def test_decision_draft_cycles_actions_and_accepts_free_text_with_choices():
    tui = DashboardTui(object())
    tui.state.detail = JsonMap(
        item=JsonMap(
            id="b-1",
            choices=[
                JsonMap(id="first", label="First"),
                JsonMap(id="second", label="Second"),
            ],
        ),
        revision="rev-1",
        allowed_actions=["decision.answer", "decision.close", "decision.defer"],
    )
    tui.state.detail_route = "decisions"
    tui.state.action = draft_for(tui.state.detail)

    assert tui.state.action is not None
    assert tui.state.action.kind == "decision.answer"
    assert tui.state.action.field == "choice_id"
    assert tui.handle_key(20, 120)
    assert tui.state.action.field == "reply"
    assert tui.handle_key(14, 120)
    assert tui.state.action.kind == "decision.close"
    assert tui.state.action.field == "reason"
    assert tui.handle_key(14, 120)
    assert tui.state.action.kind == "decision.defer"


@pytest.mark.parametrize(
    ("kind", "state"),
    [("decision.close", "closed"), ("decision.defer", "deferred")],
)
def test_terminal_submits_close_and_defer_actions(kind: str, state: str):
    class Reader:
        def get(self, _path: str, _filters: object = None) -> JsonMap:
            return JsonMap(sources=JsonMap(), data=JsonMap(items=[]))

        def lookup_action(self, _request_id: str) -> JsonMap | None:
            return JsonMap(routing_status="routed")

        def post(self, _path: str, payload: JsonMap) -> JsonMap:
            assert payload["kind"] == kind
            assert payload["input"] == {"reason": "later"}
            return JsonMap(state=state, request_id=payload["request_id"])

    tui = DashboardTui(Reader())
    tui.state.detail = JsonMap(
        item=JsonMap(id="b-1"),
        revision="rev-1",
        allowed_actions=[kind],
    )
    tui.state.detail_route = "decisions"
    tui.begin_action()
    for character in "later":
        assert tui.handle_key(ord(character), 120)
    assert tui.handle_key(19, 120)
    assert tui.state.detail_note == f"Action {state}."
    assert "Receipt " in view_status(tui.state)
    assert "routed" in view_status(tui.state)


def test_revision_conflict_preserves_reply_and_requires_confirmation() -> None:
    class Reader:
        def __init__(self) -> None:
            self.requests: list[JsonMap] = []

        def get(self, path: str, _filters: object = None) -> JsonMap:
            if path == "/decisions/b-1":
                return JsonMap(
                    data=JsonMap(
                        item=JsonMap(id="b-1", question="Updated question"),
                        revision="rev-2",
                        allowed_actions=["decision.answer"],
                    )
                )
            return JsonMap(data=JsonMap(items=[]), sources=JsonMap())

        def lookup_action(self, _request_id: str) -> JsonMap | None:
            return None

        def post(self, _path: str, payload: JsonMap) -> JsonMap:
            self.requests.append(payload)
            if len(self.requests) == 1:
                raise RevisionConflict(
                    "The target changed. Refresh and review it again."
                )
            return JsonMap(state="recorded")

    reader = Reader()
    tui = DashboardTui(reader)
    tui.state.detail = JsonMap(
        item=JsonMap(id="b-1", question="Original question"),
        revision="rev-1",
        allowed_actions=["decision.answer"],
    )
    tui.state.detail_route = "decisions"
    tui.begin_action()
    assert tui.state.action is not None
    tui.state.action.value = "Draft reply"
    tui.submit_action()

    assert len(reader.requests) == 1
    assert tui.state.action is not None
    assert tui.state.action.revision == "rev-2"
    assert tui.state.action.value == "Draft reply"
    assert tui.state.action.request_id != reader.requests[0]["request_id"]
    assert tui.state.detail is not None
    assert tui.state.detail["item"]["question"] == "Updated question"
    tui.submit_action()
    assert reader.requests[1]["input"] == {"reply": "Draft reply"}
    assert reader.requests[1]["expected_revision"] == "rev-2"
