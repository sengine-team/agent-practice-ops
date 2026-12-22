"""Division ready handoffs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    division_ready_active,
    divisions,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject


READY_GRACE_S = 300.0

READY_PLAN_WINDOW_S = 24 * 3600.0


@dataclass(frozen=True)
class ReadyScope:
    """Time window, grace period, preloaded activity, and git runner for a scan."""

    root: Path
    moment: float
    grace_s: float = READY_GRACE_S
    window_s: float = READY_PLAN_WINDOW_S
    obsolete: frozenset[str] = frozenset()
    git: Runner | None = None
    activity: division_ready_active.ActivityIndex | None = None
    held: frozenset[str] = frozenset()
    handoff_filter: Callable[[JsonObject], bool] = bool


def _handoff_refs(row: Mapping[str, object]) -> frozenset[str]:
    text = f"{row.get('id') or ''} {row.get('title') or ''} {row.get('message') or ''}"
    return division_ready_active.work_refs(text)


def ready_handoffs(
    safe: str,
    scope: ReadyScope,
    index: division_ready_active.ActivityIndex,
    division: str,
    clear: Callable[[frozenset[str]], bool] = lambda _refs: True,
) -> list[str]:
    out: list[str] = []
    rows = divisions.read_json_list(scope.root / "handoffs" / f"{safe}.json")
    priority = {"high": 0, "low": 2}
    candidates = filter(scope.handoff_filter, rows)
    for row in sorted(
        candidates, key=lambda row: priority.get(str(row.get("priority")), 1)
    ):
        hid = str(row.get("id") or "")
        delivered = division_ready_active.num_field(row.get("delivered"))
        standing = bool(str(row.get("run_length") or "").strip())
        settled = index.runs_settled_at(division, row.get("runs"))
        if row.get("done") is not None or row.get("inbox") or settled is None:
            continue
        pending = not standing and hid not in scope.held and hid not in scope.obsolete
        since = None if delivered is None else max(delivered, settled)
        aged = since is not None and scope.moment - since >= scope.grace_s
        if pending and aged and clear(_handoff_refs(row)):
            out.append(f"handoff {hid}: {row.get('title') or hid}")
    return out
