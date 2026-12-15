"""``agent-ops desks``: show, sleep and wake standing division desks."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, Protocol

from agent_ops import config, desk_hook, desk_sleep, desk_wake, divisions, oversee
from agent_ops.commands import make_runner
from agent_ops.desk_handoffs import message as message
from agent_ops.desk_handoffs import notify as notify

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from agent_ops.herdr_launch import PermSpec

type PermFn = Callable[[str, int, str | None], PermSpec]


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def register(sub: _SubParsers, perm_fn: PermFn) -> None:
    """Add ``agent-ops desks`` and let handoffs, messages and briefs wake desks."""
    cmd = sub.add_parser("desks", help="show, sleep or wake division desks")
    actions = cmd.add_subparsers(dest="desks_command")
    sleep = actions.add_parser("sleep", help="sleep idle desks (all by default)")
    _ = sleep.add_argument("divisions", nargs="*", help="division names or tags")
    _ = sleep.add_argument("--dry-run", action="store_true", help="only report")
    _ = sleep.add_argument(
        "--wait", type=float, default=300.0, help="seconds to wait for handoff notes"
    )
    wake = actions.add_parser("wake", help="start a sleeping desk now")
    _ = wake.add_argument("division", help="division name, tag or desk agent")
    _ = wake.add_argument("--reason", default="manual", help="recorded in events")
    desk_hook.register(
        lambda target, reason: desk_wake.wake_division(
            target, reason, start=(oversee.ensure_oversee, perm_fn("route", 1, None))
        )
    )


def _targets(names: list[str]) -> list[divisions.Division] | str:
    loaded = divisions.load_divisions()
    if not names:
        return list(loaded.values())
    found = [desk_wake.resolve(name, loaded) for name in names]
    missing = [name for name, div in zip(names, found, strict=True) if div is None]
    if missing:
        return f"no division desk named {', '.join(missing)} (oversee never sleeps)"
    return [div for div in found if div is not None]


def _sleep(args: argparse.Namespace) -> int:
    targets = _targets([str(n) for n in getattr(args, "divisions", [])])
    if isinstance(targets, str):
        print(f"agent-ops: {targets}", file=sys.stderr)
        return 2
    minutes = config.load_config().desk_sleep_minutes
    opts = desk_sleep.SleepOptions(
        idle_after_s=minutes * 60.0,
        wait_s=max(0.0, float(getattr(args, "wait", 300.0))),
        dry_run=bool(getattr(args, "dry_run", False)),
    )
    for line in desk_sleep.sleep_desks(
        targets, make_runner("herdr"), divisions.load_divisions(), opts
    ):
        print(line)
    return 0


def cmd_args(args: argparse.Namespace) -> int:
    """Run ``agent-ops desks [sleep|wake]``."""
    action = str(getattr(args, "desks_command", "") or "")
    if action:
        denied = divisions.require_orchestrator(os.environ)
        if denied is not None:
            print(f"agent-ops: {denied}", file=sys.stderr)
            return 1
    if action == "sleep":
        return _sleep(args)
    if action == "wake":
        name, reason = str(args.division), str(args.reason)
        outcome = desk_hook.wake(name, reason) or "skipped"
        print(f"{name}: {outcome}")
        return 0 if outcome in ("started", "awake") else 1
    for line in desk_wake.desk_lines(make_runner("herdr"), divisions.load_divisions()):
        print(line)
    return 0
