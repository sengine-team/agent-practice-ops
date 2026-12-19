"""Resume a flagless agy leader on its own conversation, with its launch flags.

Herdr restore relaunches an agy desk as a bare ``agy --conversation ID``,
dropping the ``--settings`` permissions and the route identity Agent Ops
launches it with. Rotation relaunches that same conversation with the flags,
so the leader keeps its context and its open work need not block it.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import inbox_cutover, oversee_sessions, rotate_herdr, rotate_policy
from agent_ops.jsontypes import is_list
from agent_ops.oversee_target import foreground, route_env

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader

type Resume = Callable[[str | None, str, str], tuple[str, str]]


def resumable_conversation(runner: Runner, leader: Leader) -> str:
    """The conversation an idle or done, flagless agy leader can resume, or empty.

    Only an idle or done leader qualifies, so no running prompt is interrupted.
    """
    if leader.kind != "agy" or leader.status not in {"idle", "done"}:
        return ""
    res = runner(["pane", "process-info", "--pane", leader.pane_id])
    for proc in foreground(res.stdout):
        argv = proc.get("argv")
        if not is_list(argv) or not argv or Path(str(argv[0])).name != "agy":
            continue
        args = [str(a) for a in argv]
        degraded = "--settings" not in args or not route_env(proc.get("pid"))
        if degraded and "--conversation" in args[:-1]:
            return args[args.index("--conversation") + 1]
    return ""


def preempt(runner: Runner, leader: Leader, resume: Resume | None) -> str:
    """Hold a fenced general desk or resume a flagless agy leader; else empty."""
    if leader.div_arg is None and inbox_cutover.fenced(inbox_cutover.OVERSEE):
        return f"held {leader.label} (Oversee inbox cutover)"
    if resume is None or not (conversation := resumable_conversation(runner, leader)):
        return ""
    return _resume(runner, leader, conversation, resume)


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
