from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING
from wsgiref.util import setup_testing_defaults

from agent_ops.dashboard_actions import ActionError, ActionStatus, Receipt
from agent_ops.dashboard_http import Access, DashboardApplication
from agent_ops.dashboard_http_actions import ActionGateway
from agent_ops.dashboard_snapshot import DashboardSnapshot

if TYPE_CHECKING:
    from collections.abc import Mapping

ASSETS = Path(__file__).resolve().parents[1] / "dashboard_web"
TOKEN = "test-token-" + "0123456789" * 4
HOST = "127.0.0.1:8765"
REQUEST_ID = "00000000-0000-4000-8000-000000000028"


def request(
    app: DashboardApplication,
    path: str,
    *,
    method: str = "GET",
    body: object | None = None,
    origin: str | None = None,
    host: str = HOST,
) -> tuple[str, dict[str, object]]:
    environ: dict[str, object] = {}
    setup_testing_defaults(environ)
    resource, _, query = path.partition("?")
    environ.update(
        {
            "REQUEST_METHOD": method,
            "HTTP_HOST": host,
            "PATH_INFO": resource,
            "QUERY_STRING": query,
            "HTTP_AUTHORIZATION": f"Bearer {TOKEN}",
        }
    )
    if body is not None:
        encoded = json.dumps(body).encode()
        environ.update(
            {
                "CONTENT_LENGTH": str(len(encoded)),
                "CONTENT_TYPE": "application/json",
                "wsgi.input": BytesIO(encoded),
            }
        )
    if origin is not None:
        environ["HTTP_ORIGIN"] = origin
    response: list[object] = []

    def start(
        status: str, _headers: list[tuple[str, str]], _exc: object = None
    ) -> None:
        response.append(status)

    body_bytes = b"".join(app(environ, start))
    return str(response[0])[:3], json.loads(body_bytes)


def test_actions_are_disabled_without_an_explicit_start_flag() -> None:
    snapshot = DashboardSnapshot()
    app = DashboardApplication(
        snapshot.read, Access(frozenset({HOST}), TOKEN), assets=ASSETS
    )
    assert request(app, "/api/v1/actions", method="POST", body={})[0] == "405"


def test_actions_commit_recover_and_overlay_live_detail() -> None:
    receipt = Receipt(
        REQUEST_ID,
        "decision.answer",
        "b-1",
        "1970-01-01T00:01:41Z",
        "b-1",
        "recorded",
    )
    payload = {
        "request_id": REQUEST_ID,
        "kind": "decision.answer",
        "target_id": "b-1",
        "expected_revision": "r1",
        "input": {"reply": "Proceed"},
    }
    committed: list[object] = []

    def apply(value: object, now: float) -> Receipt:
        committed.extend((value, now))
        return receipt

    def lookup(value: object) -> ActionStatus:
        if value != REQUEST_ID:
            raise ActionError("unknown_request")
        return ActionStatus(receipt, "routed")

    snapshot = DashboardSnapshot()
    snapshot.observe(
        "decisions", {"decisions": [{"id": "b-1", "label": "Need answer"}]}, 100
    )

    def list_only(
        view: str, target: str | None, filters: Mapping[str, str], now: float
    ) -> dict[str, object] | None:
        return None if target is not None else snapshot.read(view, target, filters, now)

    app = DashboardApplication(
        list_only,
        Access(frozenset({HOST}), TOKEN),
        assets=ASSETS,
        clock=lambda: 101,
    )
    app.set_actions(
        ActionGateway(
            apply,
            lookup,
            lambda _view, _target: {"revision": "r1", "allowed_actions": ["answer"]},
            f"http://{HOST}",
        )
    )
    status, answer = request(
        app, "/api/v1/actions", method="POST", body=payload, origin=f"http://{HOST}"
    )
    assert status == "200"
    assert answer["state"] == "recorded"
    assert committed == [payload, 101]
    status, lookup_result = request(app, f"/api/v1/actions/{REQUEST_ID}")
    assert status == "200"
    assert lookup_result["routing_status"] == "routed"
    status, detail = request(app, "/api/v1/decisions/b-1")
    assert status == "200"
    assert detail["data"]["revision"] == "r1"
    assert detail["data"]["allowed_actions"] == ["answer"]
    assert detail["capabilities"] == {"writes": True}
    assert (
        request(
            app,
            "/api/v1/actions",
            method="POST",
            body=payload,
            origin="https://other.example",
        )[0]
        == "403"
    )


def test_action_origin_must_match_the_current_host() -> None:
    receipt = Receipt(REQUEST_ID, "hold.release", "h-1", "now", "h-1", "released")
    gateway = ActionGateway(
        lambda _payload, _now: receipt,
        lambda _request_id: ActionStatus(receipt),
        lambda _view, _target: None,
        "https://private.example",
    )
    app = DashboardApplication(
        DashboardSnapshot().read,
        Access(frozenset({HOST, "private.example"}), TOKEN),
        assets=ASSETS,
    )
    app.set_actions(gateway)
    payload = {
        "request_id": REQUEST_ID,
        "kind": "hold.release",
        "target_id": "h-1",
        "expected_revision": "r1",
        "input": {"note": "release"},
    }
    assert (
        request(
            app,
            "/api/v1/actions",
            method="POST",
            body=payload,
            host="private.example",
            origin=f"http://{HOST}",
        )[0]
        == "403"
    )
    assert (
        request(
            app,
            "/api/v1/actions",
            method="POST",
            body=payload,
            host="private.example",
            origin="https://private.example",
        )[0]
        == "200"
    )


def test_action_gateway_supports_multiple_proxy_origins_and_localhost() -> None:
    receipt = Receipt(REQUEST_ID, "hold.release", "h-1", "now", "h-1", "released")
    allowed = frozenset(
        {
            "https://host.example.invalid:8447",
            "https://host:8447",
            "https://alias.example.invalid:8447",
        }
    )
    gateway = ActionGateway(
        lambda _payload, _now: receipt,
        lambda _request_id: ActionStatus(receipt),
        lambda _view, _target: None,
        "https://host.example.invalid:8447",
        allowed_origins=allowed,
    )
    app = DashboardApplication(
        DashboardSnapshot().read,
        Access(
            frozenset(
                {
                    HOST,
                    "localhost:8765",
                    "host.example.invalid:8447",
                    "host:8447",
                    "alias.example.invalid:8447",
                }
            ),
            TOKEN,
        ),
        assets=ASSETS,
    )
    app.set_actions(gateway)
    payload = {
        "request_id": REQUEST_ID,
        "kind": "hold.release",
        "target_id": "h-1",
        "expected_revision": "r1",
        "input": {"note": "release"},
    }
    for host, origin in (
        (
            "host.example.invalid:8447",
            "https://host.example.invalid:8447",
        ),
        ("host:8447", "https://host:8447"),
        ("alias.example.invalid:8447", "https://alias.example.invalid:8447"),
        ("localhost:8765", "http://localhost:8765"),
    ):
        assert (
            request(
                app,
                "/api/v1/actions",
                method="POST",
                body=payload,
                host=host,
                origin=origin,
            )[0]
            == "200"
        )
    assert (
        request(
            app,
            "/api/v1/actions",
            method="POST",
            body=payload,
            host="host:8447",
            origin="https://host.example.invalid:8447",
        )[0]
        == "403"
    )
