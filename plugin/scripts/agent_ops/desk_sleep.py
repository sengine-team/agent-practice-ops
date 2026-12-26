from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import (
    desk_close,
    desk_idle,
    desk_screen,
    divisions,
    message_delivery,
    oversee_sessions,
    wake,
)
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject
    from agent_ops.rotate_policy import Leader


from agent_ops.desk_sleep_checks import Pass as _Pass
from agent_ops.desk_sleep_checks import SleepOptions as SleepOptions
from agent_ops.desk_sleep_checks import check as _check
from agent_ops.desk_sleep_checks import finish as _finish


def _first_look(div: divisions.Division, run: _Pass) -> bool:
    label = divisions.workspace_label(div)
    leader, blockers, view = _check(div, run, run.opts.idle_after_s)
    if leader is None or view is None or blockers:
        run.add(f"kept {label} awake ({'; '.join(blockers)})")
        return False
    ready = bool(view.quota) or desk_close.handoff_ready(div, leader)
    if run.opts.dry_run:
        note = "" if ready else " after a handoff note"
        run.add(f"would sleep {label}{note}")
        return False
    if ready:
        run.add(_finish(div, run, requested=False))
        return False
    try:
        held = desk_close.request_handoff(div, leader, run.herdr.runner)
    except (OSError, ValueError) as exc:
        held = str(exc)
    if held:
        reason = f"handoff request held: {held}"
        log_event("desk-sleep-skipped", division=div.name, reason=reason)
        run.add(f"kept {label} awake ({reason})")
        return False
    run.add(f"asked {label} for a handoff note")
    return True


def _wait(waiting: Sequence[divisions.Division], run: _Pass) -> None:
    deadline = run.opts.clock() + run.opts.wait_s
    while waiting and run.opts.clock() < deadline:
        run.opts.pause(run.opts.poll_s)
        run.herdr = desk_idle.Herdr.read(run.herdr.runner)
        if all(
            (lead := run.herdr.leader(d, run.configured)) is not None
            and lead.status in desk_idle.RESTING
            and (desk_close.handoff_ready(d, lead) or _quota_seen(run.herdr, lead))
            for d in waiting
        ):
            return


def _quota_seen(herdr: desk_idle.Herdr, lead: Leader) -> bool:
    return bool(desk_screen.read_screen(herdr.runner, lead.pane_id, lead.kind)[2])


def sleep_desks(
    targets: Sequence[divisions.Division],
    runner: Runner,
    configured: Mapping[str, divisions.Division],
    opts: SleepOptions,
) -> list[str]:
    run = _Pass(configured, opts, desk_idle.Herdr.read(runner))
    if not run.herdr.workspaces:
        run.add("herdr unavailable; no desk slept")
        return run.lines
    waiting = [div for div in targets if _first_look(div, run)]
    if not waiting:
        return run.lines
    labels = ", ".join(divisions.workspace_label(d) for d in waiting)
    run.add(f"waiting up to {int(opts.wait_s)}s for handoff notes from {labels}")
    _wait(waiting, run)
    for div in waiting:
        run.add(_finish(div, run, requested=True))
    return run.lines


def _chat_agent(
    agents: Sequence[JsonObject], pane: str, name: str
) -> JsonObject | None:
    wanted = {(pane, ""), (pane, name)}
    return next(
        (a for a in agents if (a.get("pane_id"), a.get("name", "")) in wanted), None
    )


def _chat_ready(agent: JsonObject, runner: Runner, pane: str) -> tuple[str, str, bool]:
    status = str(agent.get("agent_status", "")).lower()
    token = f"{status}:{agent.get('completion_seq')}"
    dialog, draft, _ = desk_screen.read_screen(runner, pane, str(agent.get("kind", "")))
    return status, token, not any((status not in desk_idle.RESTING, dialog, draft))


def _close_owner_chat(
    row: tuple[str, str, str, str], runner: Runner, token: str, idle_s: float
) -> str:
    sub, div, pane, name = row
    again = _chat_agent(desk_idle.Herdr.read(runner).agents, pane, name)
    if again is None or _chat_ready(again, runner, pane)[1:] != (token, True):
        return f"kept owner chat {sub} (activity before close)"
    if runner(["pane", "close", pane]).returncode:
        return f"failed to close owner chat {sub} ({div})"
    log_event(
        "owner-chat-sleep",
        subject=sub,
        division=div,
        pane=pane,
        idle_s=round(idle_s, 1),
    )
    return f"closed owner chat {sub} ({div})"


def _sleep_one_chat(
    raw: JsonObject,
    herdr: desk_idle.Herdr,
    opts: SleepOptions,
    allowed: set[str],
    idle_after_s: float,
) -> str:
    sub, div = str(raw.get("subject", "")), str(raw.get("division", ""))
    pane, name = str(raw.get("pane_id", "")), str(raw.get("agent", ""))
    if not all((pane, sub != "oversee-owner-chat", div in allowed)):
        return ""
    agent = _chat_agent(herdr.agents, pane, name)
    if agent is None:
        return ""
    status, token, ready = _chat_ready(agent, herdr.runner, pane)
    idle_s = oversee_sessions.idle_seconds(
        f"owner-chat:{sub}",
        token,
        resting=status in desk_idle.RESTING,
        now=opts.clock(),
    )
    if not all((ready, idle_s >= idle_after_s)):
        return ""
    if opts.dry_run:
        return f"would close owner chat {sub} ({div})"
    return _close_owner_chat((sub, div, pane, name), herdr.runner, token, idle_s)


def sleep_owner_chats(
    targets: Sequence[divisions.Division],
    runner: Runner,
    opts: SleepOptions,
    *,
    idle_after_s: float = 3600.0,
    state_dir: Path | None = None,
) -> list[str]:
    """Close idle non-oversee owner-chat tabs after ``idle_after_s`` seconds."""
    herdr = desk_idle.Herdr.read(runner)
    if not herdr.workspaces:
        return []
    allowed = {d.name for d in targets} - {"", "oversee"}
    path = (state_dir or divisions.state_path()) / "chat-subjects.json"
    lines: list[str] = []
    for raw in divisions.read_json_list(path):
        line = _sleep_one_chat(raw, herdr, opts, allowed, idle_after_s)
        if line:
            lines.append(line)
            _ = opts.say(line)
    return lines


def start_cmd[T](
    run: Callable[[T, float, str], int], args: T, moment: float, cwd: str
) -> int:
    code = run(args, moment, cwd)
    if code == 0 and getattr(args, "spawn_route", False):
        texts = wake.TIMED_NOTICES
        _ = message_delivery.flush_pointers(hold_paused=texts)
    return code
