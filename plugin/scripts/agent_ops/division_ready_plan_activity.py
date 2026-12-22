"""Read local, queued and offloaded build activity for exact plan units."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import offload_return, units_store
from agent_ops.dispatch_queue_rows import CorruptError, parse
from agent_ops.dispatch_worktree_store import load_worktrees
from agent_ops.division_panes import dispatch_records, working_units

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.jsontypes import JsonObject


def _unit_named(task: str, plan: str, unit: str) -> bool:
    def named(text: str, token: str) -> bool:
        return re.search(rf"(?<![\w.-]){re.escape(token)}(?![\w./-])", text) is not None

    if f"{plan}#" in task:
        return named(task, f"{plan}#{unit}")
    return named(task, plan) and (
        re.search(rf"\b[Uu]nit\s+`?{re.escape(unit)}(?![\w-])", task) is not None
    )


def dispatch_tasks(root: Path) -> dict[Path, list[tuple[str, str]]]:
    tasks: dict[Path, list[tuple[str, str]]] = defaultdict(list)
    launched = {
        str(row.get("dispatch_id")): str(row.get("task") or "")
        for row in dispatch_records(root / "dispatches")
    }
    for record in load_worktrees(root):
        if record.status in {"active", "conflict", "merged"}:
            task = f"{launched.get(record.dispatch_id) or record.goal} {record.design}"
            tasks[Path(record.repo).resolve()].append((record.status, task))
    for record in offload_return.collectable(root, "", frozenset()):
        if record.mode == "build":
            tasks[Path(record.repo).resolve()].append(
                ("active", f"{launched.get(record.dispatch_id, '')} {record.design}")
            )
    try:
        queued, _ = parse(root / "dispatch-queue.json")
    except CorruptError:
        queued = []
    for item in queued:
        if item.mode == "build":
            tasks[Path(item.repo).resolve()].append(
                ("queued", f"{item.task} {item.design}")
            )
    return tasks


def live_units(agents: Sequence[JsonObject]) -> set[tuple[Path, str, str]]:
    live: set[tuple[Path, str, str]] = set()
    for repo, run, unit in working_units(agents):
        if (plan := units_store.load_units(repo, run)) is not None:
            live.add((repo.resolve(), plan.plan, unit))
    return live


@dataclass(frozen=True)
class Activity:
    tasks: Sequence[tuple[str, str]]
    live: set[tuple[Path, str, str]]

    def states(self, plan: str, unit: str) -> set[str]:
        """Return only dispatch states that name this exact plan unit."""
        return {status for status, task in self.tasks if _unit_named(task, plan, unit)}
