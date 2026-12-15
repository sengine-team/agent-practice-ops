"""``agent-ops desks``: show, sleep and wake standing division desks."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, Protocol

from agent_ops import (
    config,
    desk_close,
    desk_hook,
    desk_sleep,
    desk_wake,
    divisions,
    host_pin_cli,
    message_delivery,
    oversee,
)
from agent_ops.commands import make_runner
from agent_ops.desk_close import decisions as decisions
from agent_ops.desk_close import garden as garden
from agent_ops.desk_handoffs import message as message
from agent_ops.desk_handoffs import notify as notify

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence

    from agent_ops.herdr_launch import PermSpec

_DISPATCH_NOTICE_STATE = "dispatch-notice-state.json"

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
    _ = sleep.add_argument("--wait", type=float, default=300.0, help="handoff wait (s)")
    wake = actions.add_parser("wake", help="start a sleeping desk now")
    _ = wake.add_argument("division", help="division name, tag or desk agent")
    _ = wake.add_argument("--reason", default="manual", help="recorded in events")
    host_pin_cli.register_pin(actions)

    busy = False

    def _hook(target: str, reason: str) -> str:
        nonlocal busy
        if busy:
            return ""
        busy = True
        try:
            start = (oversee.ensure_oversee, perm_fn("route", 1, None))
            out = desk_wake.wake_division(target, reason, start=start)
            _wake_for_brief(target, reason)
            return out
        finally:
            busy = False

    desk_hook.register(_hook)


_SEVS = frozenset({"[info]", "[decision]", "[blocker]"})


def _self_lead(div: str) -> bool:
    env = os.environ
    keys = ("AGENT_OPS_DISPATCH_ID", "AGENT_RUNS_UNIT", "AGENT_OPS_INTERACTIVE")
    raw = env.get("AGENT_OPS_DIVISION") or env.get("AGENT_RUNS_DIVISION") or ""
    if not raw.strip() or any(env.get(k) for k in keys):
        return False
    loaded = divisions.load_divisions()
    a, b = divisions.find_division(raw, loaded), divisions.find_division(div, loaded)
    return (a.name if a else raw.strip()) == (b.name if b else div)


def _wake_for_brief(target: str, reason: str) -> None:
    parts = reason.split(None, 3) if reason.startswith("brief ") else []
    ok = len(parts) == 4 and parts[1].startswith("b-") and parts[2] in _SEVS
    if not ok or ":" not in parts[3] or divisions.is_chat_session(os.environ):
        return
    if not _self_lead(target):
        body = f"Brief {reason.removeprefix('brief ')}"
        desk_close.wake_notice(target, f"brief:{parts[1]}", body, flush=True)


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
    opts = desk_sleep.SleepOptions(
        config.load_config().desk_sleep_minutes * 60.0,
        max(0.0, float(getattr(args, "wait", 300.0))),
        dry_run=bool(getattr(args, "dry_run", False)),
    )
    herdr, loaded = make_runner("herdr"), divisions.load_divisions()
    for line in desk_sleep.sleep_desks(targets, herdr, loaded, opts):
        print(line)
    return 0


def cmd_args(args: argparse.Namespace) -> int:
    """Run ``agent-ops desks [sleep|wake|pin]``."""
    action = str(getattr(args, "desks_command", "") or "")
    read_only = action == "pin" and host_pin_cli.is_read_only(args)
    if (
        action
        and not read_only
        and (denied := divisions.require_orchestrator(os.environ)) is not None
    ):
        print(f"agent-ops: {denied}", file=sys.stderr)
        return 1
    if action == "sleep":
        return _sleep(args)
    if action == "wake":
        name, reason = str(args.division), str(args.reason)
        outcome = desk_hook.wake(name, reason) or "skipped"
        print(f"{name}: {outcome}")
        return 0 if outcome in ("started", "awake") else 1
    if action == "pin":
        return host_pin_cli.cmd_pin(args)
    for line in desk_wake.desk_lines(make_runner("herdr"), divisions.load_divisions()):
        print(line)
    return 0


def notify_outcomes(notices: Sequence[tuple[str, str, str]]) -> None:
    """Queue deduplicated dispatch notices per state transition and flush pointers."""
    if notices:
        path = divisions.state_path() / _DISPATCH_NOTICE_STATE
        with divisions.file_lock(path):
            seen = desk_wake.load_notice_state(path)
            updates: dict[str, str] = {}
            for div, key, body in notices:
                did = desk_wake.dispatch_id_from_key(key)
                if did and seen.get(did) == key:
                    continue
                if desk_close.wake_notice(div, key, body) and did:
                    seen[did] = updates[did] = key
            if updates:
                desk_wake.write_notice_state(path, seen)
    _ = message_delivery.flush_pointers()
