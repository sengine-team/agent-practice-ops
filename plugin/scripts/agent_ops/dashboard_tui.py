"""Curses dashboard entry point for a caller using curses.wrapper."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.dashboard_tui_data import DashboardSession
from agent_ops.dashboard_tui_keys import handle_key
from agent_ops.dashboard_tui_render import draw, run
from agent_ops.dashboard_tui_state import DashboardState as DashboardState
from agent_ops.dashboard_tui_transport import DashboardClient as DashboardClient
from agent_ops.dashboard_tui_transport import DashboardError as DashboardError

if TYPE_CHECKING:
    import curses


class DashboardTui(DashboardSession):
    def handle_key(self, key: int, width: int) -> bool:
        return handle_key(self, key, width)

    def draw(self, screen: curses.window) -> None:
        draw(self, screen)

    def run(self, screen: curses.window) -> None:
        run(self, screen)
