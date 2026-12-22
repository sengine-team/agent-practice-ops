"""Arguments for the handoff command group."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import argparse


def _add_priority_flags(cmd: argparse.ArgumentParser) -> None:
    grp = cmd.add_mutually_exclusive_group()
    _ = grp.add_argument(
        "--priority",
        choices=("urgent", "high", "normal", "low"),
        default="",
        help="priority level (urgent|high|normal|low)",
    )
    _ = grp.add_argument(
        "--urgent", action="store_true", help="shorthand for --priority urgent"
    )


class SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def configure_queue(cmd: argparse.ArgumentParser) -> SubParsers:
    """Register queue commands and return the group for delivery commands."""
    sub = cmd.add_subparsers(dest="handoff_command", required=True)
    add_cmd = sub.add_parser("add", help="queue a deterministic handoff to a division")
    _ = add_cmd.add_argument("division", help="target division name or short acronym")
    _ = add_cmd.add_argument("title", help="short handoff title")
    _ = add_cmd.add_argument("message", help="concise handoff instructions")
    _ = add_cmd.add_argument(
        "--live-host",
        action="append",
        default=[],
        help="require verified rollout on this host (repeatable)",
    )
    _ = add_cmd.add_argument(
        "--live-check",
        action="append",
        default=[],
        help="require this passing check on every live host (repeatable)",
    )
    _ = add_cmd.add_argument("--repo", default="", help="optional target repo")
    _ = add_cmd.add_argument(
        "--after", default="", help="wait up to 30m for a handoff to close"
    )
    _ = add_cmd.add_argument(
        "--inbox", action="store_true", help="queue for out-of-band receipt"
    )
    _ = add_cmd.add_argument(
        "--run",
        dest="run_length",
        default="",
        metavar="LENGTH",
        help="request time-boxed batches of this length (such as 8h) until the "
        "ready list is done",
    )
    _ = add_cmd.add_argument(
        "--receipt", default="", help="stable ID for a producer retry"
    )
    _ = add_cmd.add_argument(
        "--no-dedupe",
        action="store_true",
        help="file a new handoff even when an open one has the same cause",
    )
    _add_priority_flags(add_cmd)

    migrate = sub.add_parser(
        "migrate-oversee", help="move reconciled pending Oversee IDs under hold"
    )
    selection = migrate.add_mutually_exclusive_group(required=True)
    _ = selection.add_argument("ids", nargs="*")
    _ = selection.add_argument("--resume", action="store_true")

    list_cmd = sub.add_parser("list", help="list queued handoffs")
    _ = list_cmd.add_argument("--division", default="", help="filter to one division")
    _ = list_cmd.add_argument(
        "--status",
        choices=("pending", "queued", "delivered", "done"),
        help="pending includes queued and delivered handoffs",
    )
    _ = list_cmd.add_argument("--all", dest="include_done", action="store_true")
    _ = list_cmd.add_argument("--limit", type=int, default=None, metavar="N")
    _ = list_cmd.add_argument("--full", action="store_true")
    _ = list_cmd.add_argument("--json", dest="json_out", action="store_true")
    _ = list_cmd.add_argument(
        "--inbox", action="store_true", help="only unacknowledged inbox handoffs"
    )
    _ = list_cmd.add_argument(
        "--new",
        "--since-last-wake",
        dest="new_only",
        action="store_true",
        help="only unread inbox notices from or since the last wake",
    )
    _add_priority_flags(list_cmd)
    return sub
