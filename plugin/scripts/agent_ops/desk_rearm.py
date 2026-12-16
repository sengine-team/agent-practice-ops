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
    moment: float,
    *,
    owed: bool,
) -> bool:
    unread = [item for item in inbox if item.delivered is None and item.done is None]
    if unread and not owed:
        known: set[str] = set()
        last = max(item.created for item in unread)
        for key in {queue, *(item.division for item in unread)}:
            known.update(wake.notified_batches(key))
            try:
                last = max(last, wake.notified_mark(key).stat().st_mtime)
            except FileNotFoundError:
                continue
        if (
            any(item.id not in known for item in unread)
            or moment - last >= wake.STUCK_HANDOFF_SECONDS
        ):
            divisions.atomic_write(wake.pointer_mark(queue), agent)
    cutoff = moment - wake.STUCK_HANDOFF_SECONDS
    return any(owed or item.created > cutoff for item in unread)


def return_stale_leaders(
    configured: Mapping[str, divisions.Division],
    agents: Sequence[Mapping[str, object]],
    moment: float,
) -> None:
    live = {n for row in agents if isinstance(n := row.get("name"), str) and n}
    oversee = divisions.OVERSEE_DIVISION
    gate = handoffs.inbox_cutover
    if not live or gate.migration_pending() or gate.mode() not in ("legacy", "inbox"):
        return
    for item in handoffs.list_handoffs(inbox=True):
        agent = item.division.removeprefix("agent:")
        if not item.division.startswith("agent:ovr-") or ":" in agent:
            continue
        if agent in live or divisions.find_desk(agent, configured) is not None:
            continue
        note = f"Unreceivable {item.division} {item.id}. {item.message}"
        _ = handoffs.add_handoff(
            handoffs.HandoffInput(
                oversee, item.title, note, inbox=True, priority=item.priority
            ),
            now=moment,
            receipt=wake.receipt_id(oversee, "", f"stale-leader:{item.id}"),
        )
        _ = handoffs.mark_done(item.id, now=moment)
        _ = wake.mark_oversee_owed()


def leaderless_status(runner: Runner, leader: Leader) -> str:
    panes, tabs = rotate_herdr.non_int_panes(runner, leader.ws_id)
    labels = {
        str(row.get("label") or tabs.get(str(row.get("tab_id")), ""))
        for row, _ in panes
    }
    if labels in (
        {f"{leader.label}-{SLEEP_TAB_SUFFIX}"},
        {f"{leader.ws_label}-{SLEEP_TAB_SUFFIX}"},
    ):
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
