"""The two listeners have disjoint credentials and the socket guards every route."""

from __future__ import annotations

import argparse
import os
import socket
import sys
import tempfile
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    dashboard_http,
)
from agent_ops import (
    dashboard_http_app as web,
)
from agent_ops import (
    dashboard_http_routes as routes,
)
from agent_ops import (
    dashboard_http_socket as unix,
)
from agent_ops.dashboard_actions import ActionStatus, Receipt
from agent_ops.dashboard_http import Access, DashboardApplication, ServeIdentity
from agent_ops.dashboard_http_actions import ActionGateway

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

LOGIN = "operator@example.invalid"
HOST = "host.example.invalid:8447"
ORIGIN = "https://" + HOST
READ = "/api/v1/overview"
WRITE = "/api/v1/actions"
ASSETS = Path(__file__).resolve().parents[1] / "dashboard_web"


def _app(access: Access | ServeIdentity) -> DashboardApplication:
    app = DashboardApplication(lambda *_: {"data": {}}, access, assets=ASSETS)
    receipt = Receipt("id", "decision.answer", "b-1", "now", "b-1", "recorded")
    app.set_actions(
        ActionGateway(
            lambda *_: receipt,
            lambda _: ActionStatus(receipt, "routed"),
            lambda *_: None,
            ORIGIN,
            require_origin=True,
        )
    )
    return app


def _call(
    app: DashboardApplication, path: str, login: str = LOGIN, **headers: object
) -> int:
    env: dict[str, object] = {
        "PATH_INFO": path,
        "HTTP_HOST": HOST,
        "REQUEST_METHOD": "POST" if path == WRITE else "GET",
        "HTTP_TAILSCALE_USER_LOGIN": login,
        "HTTP_ORIGIN": ORIGIN,
        "HTTP_X_AGENT_OPS_DASHBOARD": "1",
        "HTTP_SEC_FETCH_SITE": "same-origin",
        "CONTENT_TYPE": "application/json",
        "CONTENT_LENGTH": "2",
        "wsgi.input": BytesIO(b"{}"),
        **headers,
    }
    codes: list[int] = []

    def start(status: str, fields: list[tuple[str, str]]) -> None:
        codes.append(int(status[:3]))
        assert dict(fields)["Cache-Control"] == "no-store"

    body = b"".join(app(env, start))
    assert LOGIN.encode() not in body
    return codes[0]


def test_every_path_requires_operator() -> None:
    app = _app(ServeIdentity(ORIGIN, LOGIN))
    paths = set(web._STATIC) | {WRITE, WRITE + "/id", READ, "/api/v1/usage"}
    for view in routes._DETAILS:
        paths.update((f"/api/v1/{view}", f"/api/v1/{view}/id"))
    for path in paths:
        assert _call(app, path, "") == 401, path
        assert _call(app, path, "other@example.invalid") == 403, path
        assert _call(app, path) == 200, path


def test_socket_action_requires_origin() -> None:
    app = _app(ServeIdentity(ORIGIN, LOGIN))
    assert _call(app, WRITE, HTTP_ORIGIN=None) == 403
    assert _call(app, READ, HTTP_ORIGIN=None) == 200
    assert _call(app, READ, HTTP_SEC_FETCH_SITE=None) == 200


def test_cross_site_get_and_post_refused() -> None:
    app = _app(ServeIdentity(ORIGIN, LOGIN))
    for path in (READ, WRITE):
        assert _call(app, path, HTTP_SEC_FETCH_SITE="cross-site") == 403
        assert _call(app, path, HTTP_X_AGENT_OPS_DASHBOARD=None) == 403
        assert _call(app, path, HTTP_ORIGIN="http://127.0.0.1:8765") == 403
        assert _call(app, path, HTTP_HOST="127.0.0.1:8765") == 403


def test_duplicate_or_folded_login_rejected() -> None:
    app = _app(ServeIdentity(ORIGIN, LOGIN))
    for value in (LOGIN + ", " + LOGIN, LOGIN + "\r\n " + LOGIN):
        assert _call(app, READ, value) == 403
    caps = _app(ServeIdentity(ORIGIN, LOGIN, "read"))
    assert (
        _call(caps, READ, HTTP_TAILSCALE_APP_CAPABILITIES='{"read":[],"read":[]}')
        == 403
    )
    assert _call(caps, READ, HTTP_TAILSCALE_APP_CAPABILITIES='{"read":[]}') == 200


def test_tcp_instance_never_honours_identity() -> None:
    assert _call(_app(Access.generate(frozenset({HOST}))), READ) == 401


def test_tcp_strips_tailscale_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    def allows(_access: Access, env: Mapping[str, object]) -> bool:
        assert not any(k.startswith("HTTP_TAILSCALE_") for k in env)
        return True

    monkeypatch.setattr(Access, "allows", allows)
    assert (
        _call(_app(Access.generate(frozenset({HOST}))), READ, HTTP_TAILSCALE_FUTURE="x")
        == 200
    )


def test_socket_refuses_non_root_peer() -> None:
    if os.getuid() == 0:
        pytest.skip("requires unprivileged caller")
    left, right = socket.socketpair()
    with left, right:
        assert not unix._root_peer(left)


@pytest.fixture
def short_dir() -> Generator[Path]:
    """A private directory short enough for a Unix socket path."""
    # mkdtemp adds eight characters to the prefix; Linux allows 107 bytes of path.
    longest = f"{tempfile.gettempdir()}/ao-uds.12345678/agent-ops/dashboard-serve.sock"
    short = sys.platform == "darwin" or len(os.fsencode(longest)) > 107
    with tempfile.TemporaryDirectory(
        prefix="ao-uds.", dir="/tmp" if short else None
    ) as name:
        yield Path(name).resolve()


def test_real_listener_modes_and_refusal(
    short_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.getuid() == 0:
        pytest.skip("requires an unprivileged process")
    tmp_path = short_dir
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    with socket.socket(socket.AF_UNIX) as probe:
        try:
            probe.bind(str(tmp_path / "probe"))
        except PermissionError:
            pytest.skip("sandbox denies Unix socket bind")
    path = tmp_path / "agent-ops" / "dashboard-serve.sock"
    with (
        unix.listener(_app(ServeIdentity(ORIGIN, LOGIN))),
        socket.socket(socket.AF_UNIX) as conn,
    ):
        conn.settimeout(2)
        conn.connect(str(path))
        assert conn.recv(10) == b""
        assert path.stat().st_mode & 0o777 == 0o600
    assert not path.exists()


def test_socket_request_headers() -> None:
    from types import SimpleNamespace

    server = SimpleNamespace(app=_app(ServeIdentity(ORIGIN, LOGIN)))
    for extra, code in (
        ("", "200"),
        ("Tailscale_User_Login: spoof\r\n", "400"),
        ("Tailscale-User-Login: duplicate\r\n", "400"),
    ):
        from unittest.mock import Mock

        raw = (
            f"GET {READ} HTTP/1.1\r\nHost: {HOST}\r\nTailscale-User-Login: {LOGIN}\r\nX-Agent-Ops-Dashboard: 1\r\nOrigin: {ORIGIN}\r\n{extra}\r\n"
        ).encode()
        request = Mock()
        request.makefile.return_value = BytesIO(raw)
        reply = BytesIO()
        request.sendall.side_effect = reply.write
        _ = unix._Request(request, (), server)
        assert reply.getvalue().split()[1] == code.encode()


@pytest.mark.parametrize("flag", [None, "http://flag.example"])
def test_configured_origin_applies_unless_the_flag_is_given(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str | None,
) -> None:
    config = tmp_path / "config.toml"
    _ = config.write_text('[dashboard]\norigin = "http://config.example"\n', "utf-8")
    seen: list[str] = []

    def refuse(origin: str) -> str:
        seen.append(origin)
        raise ValueError("stop before serving")

    monkeypatch.setattr(dashboard_http, "_waitress_adapter", lambda: None)
    monkeypatch.setattr(dashboard_http, "_proxy_host", refuse)
    parser = argparse.ArgumentParser()
    dashboard_http.register(parser, config_file=config)
    args = parser.parse_args(["--origin", flag] if flag else [])
    assert args.dashboard_handler(args) == 1
    assert seen == [flag or "http://config.example"]
    assert "stop before serving" in capsys.readouterr().err


def test_serve_identity_accepts_short_and_extra_hosts_and_refuses_mismatch(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config.toml"
    _ = config.write_text(
        "[dashboard]\n"
        'serve_operator_login = "operator@example.invalid"\n'
        'extra_hosts = ["alias.example.invalid:8447"]\n',
        encoding="utf-8",
    )
    parser = argparse.ArgumentParser()
    dashboard_http.register(parser, config_file=config)
    args = parser.parse_args(["--serve-socket", "--origin", ORIGIN])
    _origin, _hosts, identity = dashboard_http._proxy(args)
    assert identity is not None
    assert identity.hosts == frozenset(
        {HOST, "host:8447", "alias.example.invalid:8447"}
    )
    app = DashboardApplication(lambda *_: {"data": {}}, identity, assets=ASSETS)
    receipt = Receipt("id", "decision.answer", "b-1", "now", "b-1", "recorded")
    app.set_actions(
        ActionGateway(
            lambda *_: receipt,
            lambda _: ActionStatus(receipt, "routed"),
            lambda *_: None,
            ORIGIN,
            require_origin=True,
            allowed_origins=identity.origins,
        )
    )
    for host in (HOST, "host:8447", "alias.example.invalid:8447"):
        origin = f"https://{host}"
        assert _call(app, READ, HTTP_HOST=host, HTTP_ORIGIN=origin) == 200
        assert _call(app, WRITE, HTTP_HOST=host, HTTP_ORIGIN=origin) == 200
    assert _call(app, WRITE, HTTP_HOST=HOST, HTTP_ORIGIN="https://host:8447") == 403
    assert (
        _call(
            app, READ, HTTP_HOST="localhost:8765", HTTP_ORIGIN="http://localhost:8765"
        )
        == 403
    )
    assert dashboard_http._short_proxy_host("192.0.2.1:8447") is None
