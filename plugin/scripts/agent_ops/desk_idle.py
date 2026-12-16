"""Decide whether a standing division desk is idle enough to sleep.

``idle_blockers`` is pure: it names every reason a desk must stay awake.
``observe`` reads Herdr and the Agent Ops state files to fill a ``DeskView``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    decision_dialog,
    decision_records,
    division_pause,
    divisions,
    handoffs,
    handoffs_orders,
    herdr_panes,
    leader_load,
    message_pointer,
    oversee_sessions,
    rotate_herdr,
    rotate_policy,
    wake,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

RESTING = rotate_policy.ROTATABLE
SLEEP_REQUEST_MARK = "Agent Ops desk sleep:"


@dataclass(frozen=True)
class DeskView:
    """What a desk is doing now, as far as sleeping it is concerned."""

    status: str
    idle_s: float
    question: str = ""
    draft: bool = False
    workers: tuple[str, ...] = ()
    runs: tuple[str, ...] = ()
    int_tabs: tuple[str, ...] = ()
    handoffs: tuple[str, ...] = ()
    inbox: tuple[str, ...] = ()


def _count(items: Sequence[str], what: str) -> str:
    return f"{len(items)} {what}" if items else ""


def idle_blockers(view: DeskView, idle_after_s: float) -> list[str]:
    """Return every reason the desk must stay awake; empty means it may sleep."""
    if view.status not in RESTING:
        first = f"status {view.status or 'unknown'}"
    elif view.idle_s < idle_after_s:
        first = f"idle {int(view.idle_s // 60)}m of {int(idle_after_s // 60)}m"
    else:
        first = ""
    found = (
        first,
        view.question,
        "unsent typed input" if view.draft else "",
        _count(view.workers, "active worker(s)"),
        _count(view.runs, "active run(s)"),
        _count(view.int_tabs, "int: tab(s)"),
        _count(view.handoffs, "undelivered handoff(s)"),
        _count(view.inbox, "unread inbox message(s)"),
    )
    return [reason for reason in found if reason]


def _open_question(
    div: divisions.Division, pane: str, rows: Sequence[JsonObject]
) -> str:
    for row in rows:
        if not decision_records.open_question(row):
            continue
        asking = row.get("active") is True and row.get("division") == div.name
        if asking or (pane and row.get("pane") == pane):
            return f"open owner question {row.get('id')}"
    return ""


def _screen(runner: Runner, leader: rotate_policy.Leader) -> tuple[str, bool]:
    """Return a question-dialog reason and whether typed input sits unsent."""
    seen = runner(["agent", "read", leader.name, "--source", "visible"])
    if seen.returncode != 0:
        return "desk screen unreadable", True
    if decision_dialog.classify(seen.stdout, leader.kind) == "question":
        return "question dialog open", False
    return "", message_pointer.draft_in_composer(seen.stdout)


def _int_tabs(runner: Runner, ws_id: str) -> tuple[str, ...]:
    labels = herdr_panes.tab_label_map(runner, ws_id).values()
    return tuple(label for label in labels if divisions.is_interactive_label(label))


def pending_work(
    div: divisions.Division, now: float
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return the division's undelivered handoffs and unread inbox messages."""
    obsolete = wake.obsolete_decision_receipts(handoffs.handoffs_dir().parent)
    items = handoffs.list_handoffs(div.name)
    pending = tuple(
        h.id
        for h in items
        if not h.inbox and handoffs_orders.delivery_ready(h, now, obsolete)
    )
    unread = tuple(
        h.id
        for h in items
        if h.inbox and h.delivered is None and not is_sleep_request(h)
    )
    return pending, unread


def is_sleep_request(item: handoffs.Handoff) -> bool:
    return item.inbox and item.message.startswith(SLEEP_REQUEST_MARK)


@dataclass(frozen=True)
class Herdr:
    """One Herdr snapshot shared by every desk a pass looks at."""

    runner: Runner
    workspaces: Mapping[str, tuple[str, str]]
    agents: list[JsonObject]

    @classmethod
    def read(cls, runner: Runner) -> Herdr:
        ws_map = rotate_herdr.workspace_status_map(runner)
        agents = rotate_herdr.agent_rows(runner)
        return cls(runner, ws_map if agents is not None else {}, agents or [])

    def leader(
        self, div: divisions.Division, configured: Mapping[str, divisions.Division]
    ) -> rotate_policy.Leader | None:
        label = divisions.workspace_label(div.tag)
        return rotate_policy.find_leader(
            configured, self.agents, self.workspaces, div.tag, label
        )

    def workspace_ids(self) -> dict[str, str]:
        """Map workspace labels to Herdr IDs."""
        return {label: hit[0] for label, hit in self.workspaces.items()}


def observe(
    div: divisions.Division,
    leader: rotate_policy.Leader,
    herdr: Herdr,
    configured: Mapping[str, divisions.Division],
    now: float | None = None,
) -> DeskView:
    """Read everything ``idle_blockers`` needs for one live desk."""
    moment = time.time() if now is None else now
    idle_s = oversee_sessions.idle_seconds(
        leader.label,
        f"{leader.status}:{leader.seq}",
        resting=leader.status in RESTING,
        now=moment,
    )
    load = leader_load.collect_load(
        div, configured, herdr.agents, herdr.workspace_ids()
    )
    question = _open_question(div, leader.pane_id, decision_records.list_decisions())
    dialog, draft = _screen(herdr.runner, leader)
    pending, unread = pending_work(div, moment)
    paused = div.name in division_pause.paused()
    workers, runs = ((), ()) if paused else (load.dispatches, load.runs)
    tabs = _int_tabs(herdr.runner, leader.ws_id)
    return DeskView(
        leader.status,
        idle_s,
        question or dialog,
        draft,
        workers,
        runs,
        tabs,
        pending,
        unread,
    )
