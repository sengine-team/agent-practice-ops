from __future__ import annotations

import curses
import json
from pathlib import Path
from threading import Thread
from wsgiref.simple_server import make_server

import pytest
from agent_ops.dashboard_http import Access, DashboardApplication
from agent_ops.dashboard_snapshot import DashboardSnapshot
from agent_ops.dashboard_tui import (
    DashboardClient,
    DashboardError,
    DashboardState,
    DashboardTui,
)

ASSETS = Path(__file__).resolve().parents[1] / "dashboard_web"


class Screen:
    rows = 20
    cols = 120

    def __init__(self):
        self.lines = {}

    def erase(self):
        self.lines.clear()

    def addstr(self, y, x, value):
        self.lines[y, x] = value

    def getmaxyx(self):
        return self.rows, self.cols

    def refresh(self):
        assert self.lines

    def text(self):
        return "\n".join(self.lines.values())


def test_terminal_and_web_share_order_counts_and_freshness():
    path = Path(__file__).with_name("dashboard_fixtures") / "client_parity.json"
    expected = json.loads(path.read_text(encoding="utf-8"))
    snapshot = DashboardSnapshot()
    items = expected["data"]["items"]
    snapshot.observe("herdr", {"divisions": [], "workers": list(reversed(items))}, 100)
    with make_server("127.0.0.1", 0, None) as server:
        host = f"127.0.0.1:{server.server_port}"
        access = Access.generate(frozenset({host}))
        server.set_app(
            DashboardApplication(
                snapshot.read, access, assets=ASSETS, clock=lambda: 101
            )
        )
        loop = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        loop.start()
        try:
            client = DashboardClient(f"http://{host}", access.token)
            assert client.get("/workers") == expected
            tui = DashboardTui(client, state=DashboardState(view="work"))
            tui.refresh()
            screen = Screen()
            tui.draw(screen)
            text = screen.text()
            assert text.index("Builder [1]") < text.index("<Verify>")
            assert "ready" in text
            assert tui.handle_key(curses.KEY_DOWN, screen.cols)
            assert tui.handle_key(15, screen.cols)
            assert tui.state.focus == "detail"
            saved = tui.state.selected_id
            assert saved.endswith("w:p2")
            assert "Verify" in str(tui.state.detail)

            snapshot.observe("herdr", {"divisions": [], "workers": [items[0]]}, 101)
            tui.refresh()
            assert tui.state.selected_id == saved
            assert tui.state.detail_note

            screen.rows, screen.cols = 8, 32
            tui.draw(screen)
            assert "40x12" in screen.text().replace(" ", "")
            assert tui.state.selected_id == saved
            assert tui.handle_key(ord("q"), screen.cols)
            assert tui.handle_key(2, screen.cols)
            assert tui.state.focus == "list"
            assert not tui.handle_key(24, screen.cols)
        finally:
            server.shutdown()
            loop.join(timeout=3)


def test_terminal_refuses_plain_remote_http_and_redirects():
    with pytest.raises(ValueError, match="loopback"):
        DashboardClient("http://private.example", "token")
    requests = []

    def redirect(environ, respond):
        requests.append(environ["PATH_INFO"])
        respond("302 Found", [("Location", "/redirected"), ("Content-Length", "0")])
        return [b""]

    with make_server("127.0.0.1", 0, redirect) as server:
        loop = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        loop.start()
        try:
            client = DashboardClient(f"http://127.0.0.1:{server.server_port}", "token")
            with pytest.raises(DashboardError):
                client.get("/overview")
        finally:
            server.shutdown()
            loop.join(timeout=3)
    assert requests == ["/api/v1/overview"]
