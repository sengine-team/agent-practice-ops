"""Curses dashboard entry point for a caller using curses.wrapper."""

from __future__ import annotations

import sys
from getpass import getpass
from typing import TYPE_CHECKING

from agent_ops.dashboard_tui_data import DashboardSession
from agent_ops.dashboard_tui_keys import handle_key
from agent_ops.dashboard_tui_render import draw, run
from agent_ops.dashboard_tui_state import DashboardState as DashboardState
from agent_ops.dashboard_tui_transport import DashboardClient as DashboardClient
from agent_ops.dashboard_tui_transport import DashboardError as DashboardError

if TYPE_CHECKING:
    import argparse
    import curses


class DashboardTui(DashboardSession):
    def handle_key(self, key: int, width: int) -> bool:
        return handle_key(self, key, width)

    def draw(self, screen: curses.window) -> None:
        draw(self, screen)

    def run(self, screen: curses.window) -> None:
        run(self, screen)


def _tui_command(args: argparse.Namespace) -> int:
    import curses

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("Dashboard tui requires an interactive terminal.", file=sys.stderr)
        return 1
    try:
        client = DashboardClient(str(args.url), getpass("Dashboard token: ").strip())
        curses.wrapper(DashboardTui(client).run)
    except (ValueError, EOFError, curses.error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


def register(parser: argparse.ArgumentParser) -> None:
    _ = parser.add_argument(
        "--url", default="http://127.0.0.1:8765", help="dashboard base URL"
    )
    parser.set_defaults(dashboard_handler=_tui_command)
