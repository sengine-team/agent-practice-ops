from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions, handoffs, herdr_launch, rotate_herdr, wake
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.rotate_policy import Leader


SLEEP_TAB_SUFFIX = "sleeping"


def owed_divisions(configured: Mapping[str, divisions.Division]) -> set[str]:
    return {
        div.name
        for queue, target in wake.pointer_queues().items()
        if (
            div := divisions.find_desk(target, configured)
            or divisions.find_desk(queue.removeprefix("agent:"), configured)
        )
        is not None
    }


def rearm_unread(
    queue: str,
    agent: str,
    inbox: Sequence[handoffs.Handoff],
    *,
    owed: bool,
) -> bool:
    unread = [item for item in inbox if item.delivered is None and item.done is None]
    return bool(unread) and (owed or wake.arm_pointer(queue, agent, unread))


def _stale_leader_agent(
    queue: str, configured: Mapping[str, divisions.Division]
) -> str:
    if queue.startswith("agent:ovr-"):
        agent = queue.removeprefix("agent:")
        return "" if ":" in agent else agent
    if configured and ":" not in queue and queue != divisions.OVERSEE_DIVISION:
        return divisions.agent_name(queue)
    return ""


def return_stale_leaders(
    configured: Mapping[str, divisions.Division],
    agents: Sequence[Mapping[str, object]],
    moment: float,
) -> None:
    live = {n for row in agents if isinstance(n := row.get("name"), str) and n}
    oversee, gate = divisions.OVERSEE_DIVISION, handoffs.inbox_cutover
    if not live or gate.migration_pending() or gate.mode() not in ("legacy", "inbox"):
        return
    cleared: set[str] = set()
    for item in handoffs.list_handoffs(inbox=True):
        queue, agent = item.division, _stale_leader_agent(item.division, configured)
        if item.delivered is not None or not agent or {agent, queue} & live:
            continue
        if divisions.find_desk(queue.removeprefix("agent:"), configured) is not None:
            continue
        note = f"Unreceivable {queue} {item.id}. {item.message}"
        inp = handoffs.HandoffInput(
            oversee, item.title, note, inbox=True, priority=item.priority
        )
        _ = handoffs.add_handoff(
            inp,
            now=moment,
            receipt=wake.receipt_id(oversee, "", f"stale-leader:{item.id}"),
        )
        _ = handoffs.mark_done(item.id, now=moment)
        _ = wake.mark_oversee_owed()
        cleared.add(queue)
    for queue in sorted(cleared):
        with wake.pointer_lock(queue):
            if not wake.unread_batch(queue)[0]:
                mark = wake.pointer_mark(queue)
                for path in (mark, mark.with_suffix(".focus-idle")):
                    path.unlink(missing_ok=True)


def leaderless_status(runner: Runner, leader: Leader) -> str:
    panes, tabs = rotate_herdr.non_int_panes(runner, leader.ws_id)
    labels = {
        str(row.get("label") or tabs.get(str(row.get("tab_id")), ""))
        for row, _ in panes
    }
    sleep = (
        f"{leader.label}-{SLEEP_TAB_SUFFIX}",
        f"{leader.ws_label}-{SLEEP_TAB_SUFFIX}",
    )
    if labels in ({sleep[0]}, {sleep[1]}):
        return "sleeping"
    if (not labels and not tabs) or "" in labels:
        return "leaderless"
    return "dropped" if leader.status in {"", "unknown", "dropped"} else leader.status


def replace_with_shell(runner: Runner, ws_id: str, label: str, cwd: str) -> str:
    old_panes = rotate_herdr.list_workspace_panes(runner, ws_id)
    head = ["tab", "create", "--workspace", ws_id, "--cwd", cwd]
    made = runner([*head, "--label", label, "--no-focus"])
    data = loads_object(made.stdout) if made.returncode == 0 else None
    result = data.get("result") if data is not None else None
    root = result.get("root_pane") if isinstance(result, JsonObject) else None
    new_pane = str(root.get("pane_id") or "") if isinstance(root, JsonObject) else ""
    if new_pane:
        herdr_launch.label_pane(runner, made.stdout, new_pane, label, rename_tab=False)
        rotate_herdr.close_panes(runner, [p for p in old_panes if p != new_pane])
    return new_pane
