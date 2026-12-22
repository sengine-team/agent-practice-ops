"""Resume a flagless agy leader on its own conversation, with its launch flags.

Herdr restore relaunches an agy desk as a bare ``agy --conversation ID``,
dropping the ``--settings`` permissions and the route identity Agent Ops
launches it with. Rotation relaunches that same conversation with the flags,
so the leader keeps its context and its open work need not block it.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    herdr_trust,
    inbox_cutover,
    oversee_host,
    oversee_sessions,
    prompts,
    quota_host_policy,
    rotate_herdr,
    rotate_policy,
)
from agent_ops.jsontypes import is_list
from agent_ops.oversee_target import OverseeError, foreground, route_env

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader

type Resume = Callable[[str | None, str, str], tuple[str, str]]


def resumable_conversation(runner: Runner, leader: Leader) -> str:
    """The conversation a resting, flagless agy leader can resume, or empty.

    An idle or done leader qualifies, so no running prompt is interrupted. A
    blocked one qualifies only while its open prompt is agy's safety-check
    timeout, which the launch flags would have skipped; any other blocked
    prompt stays for the owner.
    """
    if leader.kind != "agy" or leader.status not in {"idle", "done", "blocked"}:
        return ""
    res = runner(["pane", "process-info", "--pane", leader.pane_id])
    for proc in foreground(res.stdout):
        argv = proc.get("argv")
        if not is_list(argv) or not argv or Path(str(argv[0])).name != "agy":
            continue
        args = [str(a) for a in argv]
        degraded = "--settings" not in args or not route_env(proc.get("pid"))
        if not degraded or "--conversation" not in args[:-1]:
            continue
        if leader.status == "blocked" and not safety_check_modal(
            runner, leader.pane_id
        ):
            return ""
        return args[args.index("--conversation") + 1]
    return ""


_OTHER_LINES = r"(?:\n(?!reason:).*)*?"
_SAFETY_MODAL = re.compile(
    rf"^reason: the auto-run safety check did not complete{_OTHER_LINES}"
    rf"\nrun this command\?{_OTHER_LINES}"
    rf"\n(?:> ?)?\d+\. yes, run command{_OTHER_LINES}"
    r"\n(?:> ?)?\d+\. no, cancel\Z",
    re.MULTILINE,
)


def safety_check_modal(runner: Runner, pane: str) -> bool:
    """Check that agy's open command prompt is its safety-check timeout.

    The reason, the ``Run this command?`` question and its run option must
    belong to one prompt whose ``No, cancel`` option ends the visible screen,
    so a quoted copy in the conversation above does not match.
    """
    read = runner(["agent", "read", pane, "--source", "visible"])
    lines = (" ".join(line.casefold().split()) for line in read.stdout.splitlines())
    screen = "\n".join(line for line in lines if line)
    return read.returncode == 0 and _SAFETY_MODAL.search(screen) is not None


def preempt(runner: Runner, leader: Leader, resume: Resume | None) -> str:
    """Hold a fenced or quota-blocked desk, or resume a flagless conversation."""
    if hold := cutover_hold(leader):
        return hold
    if leader.status != "working" and (
        reason := quota_blocker(leader, modal=agy_modal(runner, leader))
    ):
        return _quota_hold(leader, reason)
    if resume is None or not (conversation := resumable_conversation(runner, leader)):
        return ""
    return _resume(runner, leader, conversation, resume)


def cutover_hold(leader: Leader) -> str:
    if leader.div_arg is None and inbox_cutover.fenced(inbox_cutover.OVERSEE):
        return f"held {leader.label} (Oversee inbox cutover)"
    return ""


def agy_modal(runner: Runner, leader: Leader) -> bool:
    return (
        leader.kind == "agy"
        and bool(leader.pane_id)
        and herdr_trust.agy_quota_modal(runner, leader.pane_id)
    )


def quota_blocker(leader: Leader, *, modal: bool) -> str:
    if modal:
        return herdr_trust.AGY_QUOTA_BLOCKER
    return oversee_host.cached_agy_quota_blocker() if leader.kind == "agy" else ""


def require_desk_quota(chosen: str) -> None:
    """Refuse a new desk when even the last permitted provider is over the limit."""
    floor = quota_host_policy.DESK_MIN_LEFT_PCT
    if quota_host_policy.cached_under_floor(chosen, None, use_quota=True, floor=floor):
        raise OverseeError(
            f"Every permitted provider is over the desk usage limit; {chosen} was the last."
        )


def _quota_hold(leader: Leader, reason: str) -> str:
    return f"held {leader.label} ({reason}). Target an alternate provider with a current checkpoint."


def handoff_hold(runner: Runner, leader: Leader, pane_id: str, _kind: str) -> str:
    """Verify the current checkpoint, resting state, and any required provider change."""
    if hold := cutover_hold(leader):
        return hold
    skipped = f"skipped {leader.label} (handoff no longer ready)"
    if leader.pane_id != pane_id or leader.status not in rotate_policy.ROTATABLE | {
        "blocked"
    }:
        return skipped
    agent = divisions.agent_name(leader.div_arg)
    ready = prompts.current_handoff_ready(agent, leader.label, pane_id=pane_id)
    modal = agy_modal(runner, leader)
    reason = quota_blocker(leader, modal=modal)
    if leader.status == "blocked" and not modal and not reason:
        return skipped
    if not ready and not reason:
        return skipped
    return ""


def _resume(runner: Runner, leader: Leader, conversation: str, resume: Resume) -> str:
    if waiting := rotate_policy.retry_wait_line(leader.label):
        return waiting
    try:
        _, new_pane = resume(leader.div_arg, leader.ws_id, conversation)
    except RuntimeError as exc:
        oversee_sessions.note_rotate_failure(leader.label)
        return f"failed {leader.label}: {exc}"
    if new_pane and new_pane != leader.pane_id:
        rotate_herdr.close_panes(runner, [leader.pane_id])
    return (
        f"resumed {leader.label} -> agy ({new_pane}) "
        f"with launch flags (conversation {conversation})"
    )
