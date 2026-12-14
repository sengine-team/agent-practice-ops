"""Arguments for the handoff command group."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse


def configure_handoff_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops handoff`` subcommands."""
    sub = cmd.add_subparsers(dest="handoff_command", required=True)
    add_cmd = sub.add_parser("add", help="queue a deterministic handoff to a division")
    _ = add_cmd.add_argument("division", help="target division name or short acronym")
    _ = add_cmd.add_argument("title", help="short handoff title")
    _ = add_cmd.add_argument("message", help="concise handoff instructions")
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
        help="standing build order: the leader keeps starting ticked runs of this "
        "length (such as 8h) until the ready list is done",
    )
    _ = add_cmd.add_argument(
        "--receipt", default="", help="stable ID for a producer retry"
    )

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

    for action, help_text in (
        ("done", "mark a handoff completed"),
        ("ack", "acknowledge inbox receipt without completing the handoff"),
    ):
        finish = sub.add_parser(action, help=help_text)
        _ = finish.add_argument("id", help="exact handoff ID")

    del_cmd = sub.add_parser(
        "deliver", help="deliver undelivered handoffs to division leaders"
    )
    _ = del_cmd.add_argument("--division", default="", help="deliver one division only")
    _ = del_cmd.add_argument(
        "--skip-messages", action="store_true", help="skip held message receipts"
    )
