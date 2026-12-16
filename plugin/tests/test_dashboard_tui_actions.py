from __future__ import annotations

from agent_ops.dashboard_tui import DashboardError, DashboardTui
from agent_ops.dashboard_tui_state import JsonMap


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
