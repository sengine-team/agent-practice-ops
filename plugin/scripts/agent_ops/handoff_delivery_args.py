"""Rollout and delivery arguments for the handoff command group."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import guards_evidence, owner_direct
from agent_ops.handoff_cli_parser import configure_queue

if TYPE_CHECKING:
    import argparse


def configure_handoff_parser(cmd: argparse.ArgumentParser) -> None:
    """Register all handoff subcommands."""
    sub = configure_queue(cmd)
    require = sub.add_parser(
        "require-rollout",
        help="add required hosts and live checks to an open work handoff",
    )
    _ = require.add_argument("id")
    _ = require.add_argument("--live-host", action="append", required=True)
    _ = require.add_argument("--check", action="append", required=True)
    enrollment = sub.add_parser(
        "inbox-session", help="bind this receiving Claude session to hook delivery"
    )
    _ = enrollment.add_argument("queue")
    _ = enrollment.add_argument("--disable", action="store_true")
    stage = sub.add_parser("rollout", help="record one host's rollout evidence")
    _ = stage.add_argument("id")
    _ = stage.add_argument("host")
    _ = stage.add_argument("stage", choices=("merged", "installed", "verified"))
    _ = stage.add_argument("revision")
    _ = stage.add_argument(
        "evidence",
        help="merge/install reference or verified JSON with host, revision and checks set to true",
    )
    done_cmd = sub.add_parser("done", help="mark a handoff completed")
    _ = done_cmd.add_argument("id", help="exact handoff ID")
    owner_direct.add_option(done_cmd)
    reconcile = sub.add_parser(
        "reconcile-ready", help="preview ready checks whose items all completed"
    )
    _ = reconcile.add_argument("--division", required=True)
    _ = reconcile.add_argument(
        "--apply",
        action="store_true",
        help="acknowledge eligible checks for this receiving desk",
    )
    owner_direct.add_option(reconcile)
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
    owner_direct.add_option(ack_cmd)
    guards_evidence.add_ack_flags(ack_cmd)

    del_cmd = sub.add_parser(
        "deliver", help="deliver undelivered handoffs to division leaders"
    )
    _ = del_cmd.add_argument("--division", default="", help="deliver one division only")
    _ = del_cmd.add_argument(
        "--skip-messages", action="store_true", help="skip held message receipts"
    )
    _ = del_cmd.add_argument(
        "--timed",
        action="store_true",
        help="a timer's pass: type no ordinary work into paused desks",
    )
    _ = del_cmd.add_argument(
        "--urgent",
        action="store_true",
        help="bypass working and focus-idle holds while respecting composer drafts and surveys",
    )
