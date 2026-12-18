"""Link dispatched runs to the handoffs their task text names."""

from __future__ import annotations

import re

from agent_ops.handoff_store import link_run

_HANDOFF_ID = re.compile(r"(?<![\w-])h-[0-9a-z]+(?:-[0-9a-z]+)+")


def link_task_handoffs(task: str, dispatch_id: str) -> tuple[str, ...]:
    """Link the dispatch to every queued handoff its task names.

    Without the link a handoff worked through ``agent-ops dispatch`` keeps no
    run and Garden reports it as delivered without action. IDs that name no
    handoff are ignored.
    """
    if not dispatch_id:
        return ()
    linked: list[str] = []
    for hid in dict.fromkeys(_HANDOFF_ID.findall(task)):
        try:
            item = link_run(hid, dispatch_id)
        except (OSError, ValueError):
            continue
        if item is not None:
            linked.append(hid)
    return tuple(linked)
