"""Arguments for the handoff command group."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import guards_evidence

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
        help="request time-boxed batches of this length (such as 8h) until the "
        "ready list is done",
    )
    _ = add_cmd.add_argument(
        "--receipt", default="", help="stable ID for a producer retry"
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

    done_cmd = sub.add_parser("done", help="mark a handoff completed")
    _ = done_cmd.add_argument("id", help="exact handoff ID")
    ack_cmd = sub.add_parser(
        "ack", help="acknowledge inbox receipt without completing the handoff"
    )
    _ = ack_cmd.add_argument("ids", nargs="*", help="exact handoff ID(s)")
    _ = ack_cmd.add_argument("--division", default="", help="division for batch ack")
    _ = ack_cmd.add_argument(
        "--new",
        "--since-last-wake",
        dest="new_only",
        action="store_true",
        help="ack unread inbox notices from or since the last wake",
    )
    _ = ack_cmd.add_argument(
        "--all",
        dest="all_inbox",
        action="store_true",
        help="ack all unread inbox notices for the division",
    )
    guards_evidence.add_ack_flags(ack_cmd)

    del_cmd = sub.add_parser(
        "deliver", help="deliver undelivered handoffs to division leaders"
    )
    _ = del_cmd.add_argument("--division", default="", help="deliver one division only")
    _ = del_cmd.add_argument(
        "--skip-messages", action="store_true", help="skip held message receipts"
    )
