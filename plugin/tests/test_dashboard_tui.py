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
from agent_ops.dashboard_tui_state import JsonMap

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


class _Reader:
    def __init__(self, overview):
        self.overview = overview
        self.paths = []

    def get(self, path, filters=None):
        self.paths.append(path)
        reply = {"data": {"item": {"id": path.rsplit("/", 1)[-1]}}}
        if path == "/overview":
            reply = {"sources": {}, "data": self.overview}
        return json.loads(json.dumps(reply), object_pairs_hook=JsonMap)


def test_overview_shows_both_panels_and_opens_a_row():
    reader = _Reader(
        {
            "now_building": [
                {
                    "route": "dispatches",
                    "id": "d-1",
                    "label": "Add panels.",
                    "division": "practice",
                    "repo": "ops",
                    "state": "working",
                }
            ],
            "waiting_on_you": [],
            "waiting_on_you_stale": ["holds"],
            "counts": {},
        }
    )
    tui = DashboardTui(reader, state=DashboardState(view="overview"))
    tui.refresh()
    screen = Screen()
    tui.draw(screen)
    text = screen.text()
    assert "building: Add panels. · practice · ops · working" in text
    assert "waiting: stale: ['holds']" in text
    assert "waiting: Nothing needs you" in text
    tui.select(0)
    tui.open_selected()
    assert reader.paths[-1] == "/dispatches/d-1"
    assert tui.state.focus == "detail"


def test_decision_paging_uses_the_owner_queue_offset():
    class Reader:
        def __init__(self) -> None:
            self.filters: list[dict[str, str]] = []

        def get(self, path: str, filters: dict[str, str] | None = None) -> JsonMap:
            if path == "/decisions":
                self.filters.append(filters or {})
                offset = int((filters or {}).get("offset", "0"))
                return JsonMap(
                    sources=JsonMap(),
                    data=JsonMap(
                        total=51,
                        items=[JsonMap(id=f"q-{offset}", question="Choose")],
                    ),
                )
            return JsonMap(sources=JsonMap(), data=JsonMap(items=[]))

    reader = Reader()
    tui = DashboardTui(reader)
    tui.refresh()
    assert reader.filters == [{"state": "pending", "limit": "50", "offset": "0"}]
    assert tui.handle_key(14, 120)
    assert reader.filters[-1] == {"state": "pending", "limit": "50", "offset": "50"}
    assert tui.state.page == 1
    assert tui.handle_key(16, 120)
    assert tui.state.page == 0
