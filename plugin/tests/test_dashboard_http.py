from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from wsgiref.util import setup_testing_defaults
from wsgiref.validate import validator

import pytest
from agent_ops import dashboard_http
from agent_ops.dashboard_http import Access, DashboardApplication, serve
from agent_ops.dashboard_snapshot import DashboardSnapshot, collect, dashboard_root

ASSETS = Path(__file__).resolve().parents[1] / "dashboard_web"
TOKEN = "test-token-" + "0123456789" * 4
HOST = "127.0.0.1:8765"


def request(app, path, *, host=HOST, token=TOKEN, method="GET"):
    environ = {}
    setup_testing_defaults(environ)
    resource, _, query = path.partition("?")
    environ.update(
        {
            "REQUEST_METHOD": method,
            "HTTP_HOST": host,
            "PATH_INFO": resource,
            "QUERY_STRING": query,
            "HTTP_AUTHORIZATION": f"Bearer {token}",
        }
    )
    response = []

    def start(status, headers, exc_info=None):
        response.extend((status, dict(headers)))

    result = validator(app)(environ, start)
    try:
        body = b"".join(result)
    finally:
        result.close()
    status, headers = response
    assert int(headers["Content-Length"]) == len(body)
    assert headers["Cache-Control"] == "no-store"
    return status[:3], body, headers


@pytest.fixture
def application():
    snapshot = DashboardSnapshot()
    snapshot.observe(
        "herdr",
        {
            "divisions": [{"id": "practice", "label": "Practice"}],
            "workers": [{"id": "w:p1", "label": "Worker [1]", "division": "practice"}],
        },
        100,
    )
    return DashboardApplication(
        snapshot.read,
        Access(frozenset({HOST, "private.example"}), TOKEN),
        assets=ASSETS,
        clock=lambda: 101,
    )


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/api/v1/overview", "200"),
        ("/api/v1/workers?q=%5B1%5D&division=practice&limit=1", "200"),
        ("/api/v1/workers/w:p1", "200"),
        ("/api/v1/workers/w:p2", "404"),
        ("/api/v1/workers/?limit=1", "404"),
        ("/api/v1/workers/w:p1?limit=1", "400"),
        ("/api/v1/workers?limit=0", "400"),
        ("/api/v1/workers?limit=101", "400"),
        ("/api/v1/workers?limit=1&limit=2", "400"),
        ("/api/v1/workers?limit=abc", "400"),
        ("/api/v1/workers?q=%wat", "400"),
        ("/api/v1/workers?q=%FF", "400"),
        ("/api/v1/workers?q=" + "x" * 129, "400"),
        ("/api/v1/overview?division=practice", "400"),
        ("/api/v1/usage?window=6h&group=context", "200"),
        ("/api/v1/usage?window=30m", "400"),
        ("/api/v1/usage?q=role", "400"),
        ("/api/v1/holds?division=practice", "400"),
        ("/api/v1/runs/r1", "503"),
        ("/api/v2/workers", "404"),
    ],
)
def test_read_routes(application, path, status):
    actual, body, _ = request(application, path)
    reply = json.loads(body)
    assert actual == status
    assert reply["api_version"] == 1
    if status == "200":
        assert reply["as_of"] == "1970-01-01T00:01:41Z"
        assert reply["capabilities"] == {"writes": False}
        assert reply["sources"]["herdr"]["state"] == "ready"
    else:
        assert reply["error"]["retryable"] is (status == "503")


def test_host_exact_auth_and_method_guards(application):
    status, body, headers = request(application, "/api/v1/overview", token="wrong")
    assert status == "401"
    assert headers["WWW-Authenticate"] == "Bearer"
    assert json.loads(body)["error"]["code"] == "unauthenticated"
    for wrong in (
        "PRIVATE.example",
        "private.example:443",
        f"{HOST},private.example",
        "localhost",
    ):
        assert request(application, "/api/v1/overview", host=wrong)[0] == "403"
    assert request(application, "/api/v1/overview", host="private.example")[0] == "200"
    assert request(application, "/api/v1/overview", method="POST")[0] == "405"


def test_assets_and_server_binding(application):
    for asset in (
        "/",
        "/dashboard.js",
        "/dashboard_api.js",
        "/dashboard_render.js",
        "/dashboard_glance.js",
        "/dashboard.css",
    ):
        status, body, headers = request(application, asset, token="")
        assert status == "200"
        assert body
        assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
        assert "Access-Control-Allow-Origin" not in headers
    assert request(application, "/../pyproject.toml")[0] == "404"

    received = []

    def adapter(app, *, host, port):
        received.append((app, host, port))

    serve(application, adapter)
    assert received == [(application, "127.0.0.1", 8765)]
    with pytest.raises(ValueError, match="invalid dashboard port"):
        serve(application, adapter, port=65536)


def test_collector_waits_between_full_refreshes(tmp_path, monkeypatch):
    class Stop:
        def __init__(self):
            self.waits = []

        def is_set(self):
            return bool(self.waits)

        def wait(self, seconds):
            self.waits.append(seconds)
            return True

    class Usage:
        def __init__(self):
            self.calls = 0

        def refresh(self, _now):
            self.calls += 1

    stop = Stop()
    usage = Usage()
    monkeypatch.setattr(dashboard_http, "collect", lambda *_args: None)
    monkeypatch.setattr(dashboard_http.time, "time", lambda: 100)
    dashboard_http._collect_loop(DashboardSnapshot(), usage, tmp_path, stop)
    assert usage.calls == 1
    assert stop.waits == [dashboard_http.COLLECT_INTERVAL_SECONDS]


def test_workers_match_shared_client_fixture():
    path = Path(__file__).with_name("dashboard_fixtures") / "client_parity.json"
    expected = json.loads(path.read_text(encoding="utf-8"))
    snapshot = DashboardSnapshot()
    snapshot.observe(
        "herdr",
        {
            "divisions": [],
            "workers": list(reversed(expected["data"]["items"])),
        },
        100,
    )
    app = DashboardApplication(
        snapshot.read,
        Access(frozenset({HOST}), TOKEN),
        assets=ASSETS,
        clock=lambda: 101,
    )
    status, body, _ = request(app, "/api/v1/workers")
    assert status == "200"
    assert json.loads(body) == expected


def test_live_queue_poll_and_get_leave_corrupt_store_untouched():
    root = dashboard_root()
    root.mkdir(parents=True)
    queue = root / "dispatch-queue.json"
    queue.write_text('{"queue":[],"launches":[]}', encoding="utf-8")
    snapshot = DashboardSnapshot()
    collect(snapshot, root, 100)
    queue.write_text("{invalid", encoding="utf-8")
    collect(snapshot, root, 101)
    app = DashboardApplication(
        snapshot.read,
        Access(frozenset({HOST}), TOKEN),
        assets=ASSETS,
        clock=lambda: 102,
    )
    status, body, _ = request(app, "/api/v1/queue")
    payload = json.loads(body)
    assert status == "200"
    assert payload["sources"]["queue"]["state"] == "stale"
    assert payload["data"] == {"total": 0, "items": []}
    assert queue.read_text(encoding="utf-8") == "{invalid"
    assert list(root.iterdir()) == [queue]


def test_overview_payload_carries_glance_panels_under_api_v1():
    snapshot = DashboardSnapshot()
    app = DashboardApplication(
        snapshot.read, Access(frozenset({HOST}), TOKEN), assets=ASSETS, clock=lambda: 1
    )
    status, body, _ = request(app, "/api/v1/overview")
    payload = json.loads(body)
    assert (status, payload["api_version"]) == ("200", 1)
    assert payload["data"]["now_building"] == []
    assert payload["data"]["waiting_on_you"] == []
    assert payload["data"]["now_building_stale"] == ["runs", "dispatches"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_browser_client_fixture_passes_under_node():
    script = Path(__file__).with_name("dashboard_fixtures") / "client_parity.mjs"
    done = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_serve_command_populates_proxy_hosts_with_serve_socket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse
    from contextlib import nullcontext

    from agent_ops import dashboard_http_socket

    config = tmp_path / "config.toml"
    _ = config.write_text(
        "[dashboard]\n"
        'origin = "https://host.example.invalid:8447"\n'
        'serve_operator_login = "operator@example.invalid"\n'
        'extra_hosts = ["alias.example.invalid:8447"]\n',
        encoding="utf-8",
    )
    captured: dict[str, object] = {}

    def adapter(app: DashboardApplication, *, host: str, port: int) -> None:
        captured["tcp_app"] = app
        captured["bind"] = (host, port)

    def fake_listener(socket_app: DashboardApplication | None):
        captured["socket_app"] = socket_app
        return nullcontext()

    monkeypatch.setattr(dashboard_http, "_waitress_adapter", lambda: adapter)
    monkeypatch.setattr(dashboard_http, "dashboard_root", lambda: tmp_path / "state")
    monkeypatch.setattr(dashboard_http, "_collect_loop", lambda *_args: None)
    monkeypatch.setattr(dashboard_http_socket, "listener", fake_listener)

    parser = argparse.ArgumentParser()
    dashboard_http.register(parser, config_file=config)
    args = parser.parse_args(["--serve-socket", "--actions"])
    assert args.dashboard_handler(args) == 0
    assert captured["bind"] == ("127.0.0.1", 8765)

    tcp_app = captured["tcp_app"]
    socket_app = captured["socket_app"]
    assert isinstance(tcp_app, DashboardApplication)
    assert isinstance(socket_app, DashboardApplication)
    expected_proxy = frozenset(
        {
            "host.example.invalid:8447",
            "host:8447",
            "alias.example.invalid:8447",
        }
    )
    assert tcp_app._access.hosts == expected_proxy | {
        "127.0.0.1:8765",
        "localhost:8765",
    }
    assert socket_app._access.hosts == expected_proxy
