from __future__ import annotations

import os
import sys
import time
from typing import TYPE_CHECKING, Protocol

from agent_ops import (
    config,
    desk_handoffs,
    desk_hook,
    desk_idle,
    desk_notices,
    desk_rearm,
    desk_sleep,
    desk_wake,
    division_pause,
    division_ready_stall,
    divisions,
    divisions_hierarchy,
    handoffs,
    host_pin_cli,
    leader_load,
    message_delivery,
    oversee,
)
from agent_ops.commands import make_runner
from agent_ops.desk_handoffs import message as message
from agent_ops.desk_handoffs import notify as notify
from agent_ops.desk_notices import ack_merged as ack_merged
from agent_ops.desk_notices import decisions as decisions
from agent_ops.desk_notices import garden as garden
from agent_ops.desk_sleep import start_cmd as start_cmd

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence

    from agent_ops.herdr_launch import PermSpec

_DISPATCH_NOTICE_STATE = "dispatch-notice-state.json"

type PermFn = Callable[[str, int, str | None], PermSpec]


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def register(sub: _SubParsers, perm_fn: PermFn) -> None:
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
            _wake_for_brief(target, reason)
            return desk_wake.wake_division(target, reason, start=start)
        finally:
            busy = False

    desk_hook.register(_hook)
    desk_hook.register_pause(
        lambda t, b: leader_load.pause_notice(
            t, b, desk_idle.Herdr.read(make_runner("herdr")), desk_notices.wake_notice
        )
    )
    desk_hook.register_resume(desk_notices.resume_notice)


_SEVS = frozenset({"[info]", "[decision]", "[blocker]"})


def _wake_for_brief(target: str, reason: str) -> None:
    parts = reason.split(None, 3) if reason.startswith("brief ") else []
    ok = len(parts) == 4 and parts[1].startswith("b-") and parts[2] in _SEVS
    if not ok or ":" not in parts[3] or divisions.is_chat_session(os.environ):
        return
    if desk_wake.is_own_lead(target, os.environ):
        divisions_hierarchy.mark_self_filed(parts[1])
        return
    body = f"Brief {reason.removeprefix('brief ')}"
    desk_notices.wake_notice(target, f"brief:{parts[1]}", body, flush=True)


def _targets(names: list[str]) -> list[divisions.Division] | str:
    loaded = divisions.load_divisions()
    if not names:
        return list(loaded.values())
    found = [divisions.find_desk(name, loaded) for name in names]
    missing = [name for name, div in zip(names, found, strict=True) if div is None]
    if missing:
        return f"no division desk named {', '.join(missing)} (oversee never sleeps)"
    return [div for div in found if div is not None]


def _sleep(args: argparse.Namespace) -> int:
    targets = _targets([str(n) for n in getattr(args, "divisions", [])])
    if isinstance(targets, str):
        print(f"agent-ops: {targets}", file=sys.stderr)
        return 2
    cfg = config.load_config()
    opts = desk_sleep.SleepOptions(
        cfg.desk_sleep_minutes * 60.0,
        max(0.0, float(getattr(args, "wait", 300.0))),
        dry_run=bool(getattr(args, "dry_run", False)),
        say=lambda line: print(line, flush=True),
    )
    if not opts.dry_run and not getattr(args, "divisions", []):
        # The dispatcher tick can be off; this timer is then the only regular pass.
        try:
            desk_handoffs.flush_oversee_wake(time.time())
        except (handoffs.MigrationError, OSError) as exc:
            print(f"agent-ops: {exc}", file=sys.stderr)
    herdr, loaded = make_runner("herdr"), divisions.load_divisions()
    _ = desk_sleep.sleep_desks(targets, herdr, loaded, opts)
    _ = desk_sleep.sleep_owner_chats(
        targets, herdr, opts, idle_after_s=cfg.owner_chat_idle_minutes * 60.0
    )
    return 0


def cmd_args(args: argparse.Namespace) -> int:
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


def oversee_cmd(
    args: argparse.Namespace,
    perm_fn: PermFn,
    moment: float,
    owner_chat: Callable[[str], str] | None = None,
) -> int:
    code = oversee.cmd_oversee_args(
        args, perm_fn, desk_rearm.leaderless_status, owner_chat
    )
    if code == 0 and args.rotate and not args.handoff_pane:
        division_ready_stall.check_plan_units(moment, make_runner("herdr", seconds=5.0))
        desk_handoffs.flush_oversee_wake(moment)
    return code


def notify_outcomes(notices: Sequence[tuple[str, str, str]]) -> None:
    if notices:
        path = divisions.state_path() / _DISPATCH_NOTICE_STATE
        with divisions.file_lock(path):
            seen = desk_wake.load_notice_state(path)
            changed = False
            for div, key, body in notices:
                did = desk_wake.dispatch_id_from_key(key)
                if did and seen.get(did) == key:
                    continue
                if desk_notices.wake_notice(div, key, body) and did:
                    seen[did] = key
                    changed = True
            if changed:
                desk_wake.write_notice_state(path, seen)
    texts = division_pause.TIMED_NOTICES
    _ = message_delivery.flush_pointers(hold_paused=texts)
    _ = desk_handoffs.flush_oversee()
