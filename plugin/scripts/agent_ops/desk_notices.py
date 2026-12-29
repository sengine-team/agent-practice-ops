"""Wake notices and post-command flushes for division desks."""

from __future__ import annotations

import os
import re
import time
from contextlib import suppress
from typing import TYPE_CHECKING

from agent_ops import (
    desk_handoffs,
    division_pause,
    divisions,
    handoffs,
    merge_holds,
    merge_holds_cli,
    message_delivery,
    wake,
)

if TYPE_CHECKING:
    from collections.abc import Callable


_DISPATCH_NOTICE = re.compile(
    r"(?:Brief (?P<brief>b-\S+) \[info\]|Dispatch) (?P<dispatch>d-[^\s:]+)"
    r"(?(brief): | (?:merged `[^`]+` into [^\n]+\.\Z|pending on `[^`]+` \([^)\s]+\): ))"
)


def ack_merged(settled: Callable[[str, str], bool]) -> None:
    """Close unread notices whose ``(dispatch, brief)`` needs nothing after its merge."""
    for item in handoffs.list_handoffs(inbox=True):
        if not item.id.startswith("h-message-"):
            continue
        found = _DISPATCH_NOTICE.match(item.message)
        if found and settled(found["dispatch"], found["brief"] or ""):
            # A duplicate or migrating record stays unread; the rest still close.
            with suppress(ValueError):
                _ = handoffs.mark_done(item.id)


def wake_notice(div: str, key: str, body: str, *, flush: bool = False) -> bool:
    found = divisions.find_desk(div, divisions.load_divisions())
    if found is not None:
        cat, agent = found.name, divisions.agent_name(found)
    elif handoffs.canonical_division(div) == divisions.OVERSEE_DIVISION:
        cat = agent = divisions.OVERSEE_DIVISION
    else:
        return False
    if wake.has_notice(cat, body, key):
        return True
    opts = wake.WakeOptions(key=key, pointer=True)
    res = wake.wake_agent(agent, body, division=cat, opts=opts)
    if res.outcome == "queued":
        if found is None:
            _ = wake.mark_oversee_owed(queued=True, wake=True)
        if flush:
            _ = (
                desk_handoffs.flush_oversee()
                if found is None
                else message_delivery.flush_pointers(
                    cat, hold_paused=division_pause.TIMED_NOTICES
                )
            )
    return res.outcome == "queued"


def _close_pause_notices(desk: divisions.Division) -> None:
    moment = time.time()
    title = f"Message for {divisions.agent_name(desk)}"
    for item in handoffs.list_handoffs(desk.name, inbox=True):
        if (
            item.message == division_pause.PAUSE_NOTICE
            and item.title == title
            and item.id.startswith("h-message-")
        ):
            _ = handoffs.mark_done(item.id, now=moment)


def resume_notice(div: str, body: str) -> str:
    """Clear pause notices and pause holds for ``div``; queue one notice saying it is active."""
    found = divisions.find_desk(div, divisions.load_divisions())
    if found is None:
        return ""
    try:
        diagnostics = merge_holds_cli.settle_pause_holds(found.name, os.environ)
    except (merge_holds.HoldStoreError, OSError, UnicodeError) as exc:
        diagnostics = [f"pause holds not settled: {exc}"]
    try:
        _close_pause_notices(found)
        if not wake_notice(found.name, f"division-resumed:{time.time_ns()}", body):
            diagnostics.insert(0, "not queued")
    except (OSError, ValueError, divisions.StateReadError) as exc:
        diagnostics.insert(0, f"notice not sent: {exc}")
    return f"failed: {'; '.join(diagnostics)}" if diagnostics else "sent"


def garden[T](
    run: Callable[[T], int],
    args: T,
    moment: float,
    deliver: Callable[..., object],
) -> int:
    code = run(args)
    if code != 0 or getattr(args, "dry_run", False):
        return code
    if raw := str(getattr(args, "escalate", "") or "").strip():
        found = divisions.find_division(raw, divisions.load_divisions())
        div = found.name if found else handoffs.canonical_division(raw)
        if div not in handoffs.paused_divisions():
            _ = deliver(division=div, now=moment)
            _ = message_delivery.flush_pointers(
                div, hold_paused=division_pause.TIMED_NOTICES
            )
    if getattr(args, "notify", False):
        if getattr(args, "wake", False):
            desk_handoffs.flush_oversee_wake(moment)
        else:
            texts = division_pause.TIMED_NOTICES
            _ = message_delivery.flush_pointers(hold_paused=texts)
    return code


def decisions(run: Callable[[], int], args: object, moment: float) -> int:
    code = run()
    if (code, getattr(args, "decisions_command", "")) == (0, "tick"):
        desk_handoffs.flush_oversee_wake(moment)
    return code
