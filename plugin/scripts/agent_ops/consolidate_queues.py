"""Lock and read the active files shared with garden and the queue writers."""

from __future__ import annotations

import json
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING

from agent_ops import consolidate, divisions_io
from agent_ops.consolidate_holds import HOLD_STORE
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence
    from pathlib import Path


def read_queue(path: Path) -> list[JsonObject]:
    try:
        raw: object = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=JsonObject
        )
    except FileNotFoundError:
        return []
    except ValueError as exc:
        raise consolidate.StateError(f"Invalid queue {path}") from exc
    if not is_list(raw) or any(not isinstance(item, JsonObject) for item in raw):
        raise consolidate.StateError(f"Invalid queue {path}")
    return [item for item in raw if isinstance(item, JsonObject)]


@contextmanager
def protection_locks(state: Path) -> Generator[None]:
    # Decision writers may take brief or handoff locks while reconciling receipts.
    with ExitStack() as locks:
        for name in ("decisions.json", "paused-divisions.json", HOLD_STORE):
            _ = locks.enter_context(divisions_io.file_lock(state / name))
        for name in (
            "decisions.json",
            "paused-divisions.json",
            "preempted-divisions.json",
        ):
            _ = read_queue(state / name)
        yield


@contextmanager
def locked(state: Path, extra: Sequence[Path] = ()) -> Generator[list[Path]]:
    handoffs = state / "handoffs"
    with divisions_io.file_lock(handoffs / "queues"), ExitStack() as locks:
        paths = sorted(
            {
                *(state / "briefs").glob("*.json"),
                *handoffs.glob("*.json"),
                *(
                    p
                    for p in handoffs.glob("inbox/*.json")
                    if not p.name.endswith(".delivery.json")
                ),
                *extra,
            }
        )
        for path in paths:
            _ = locks.enter_context(divisions_io.file_lock(path))
        yield paths
