"""Read consolidation candidates and protection markers from the existing stores."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from agent_ops import consolidate_keys
from agent_ops.consolidate_holds import open_hold_ids
from agent_ops.divisions_io import read_json_list
from agent_ops.handoff_records import decode_handoff

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path

    from agent_ops.consolidate_keys import CauseKey
    from agent_ops.handoff_records import Handoff
    from agent_ops.jsontypes import JsonObject


class BriefRecord(consolidate_keys.BriefFields, Protocol):
    @property
    def id(self) -> str: ...
    @property
    def created(self) -> float: ...
    @property
    def resolved(self) -> float | None: ...
    @property
    def run_id(self) -> str: ...
    @property
    def has_hold(self) -> bool: ...


@dataclass(frozen=True)
class Candidate:
    key: CauseKey | None
    created: float
    id: str
    held: bool


def read_handoffs(state: Path) -> list[tuple[Handoff, bool]]:
    root = state / "handoffs"
    return [
        (item, bool(raw.get("source")))
        for path in sorted((*root.glob("*.json"), *root.glob("inbox/*.json")))
        if not path.name.endswith(".delivery.json")
        for raw in read_json_list(path)
        if (item := decode_handoff(raw)) is not None
    ]


def protected_ids(state: Path, handoffs: Sequence[tuple[Handoff, bool]]) -> set[str]:
    protected = open_hold_ids(state)
    protected.update(
        value
        for row in read_json_list(state / "decisions.json")
        for key, value in row.items()
        if isinstance(value, str)
        and (key.endswith("_receipt") or (key == "id" and row.get("semantic_key")))
    )
    protected.update(
        item.after_handoff
        for item, _ in handoffs
        if item.done is None and item.after_handoff
    )
    return protected


def brief_candidates(
    state: Path, decode: Callable[[JsonObject], BriefRecord | None]
) -> Iterator[Candidate]:
    for path in sorted((state / "briefs").glob("*.json")):
        for raw in read_json_list(path):
            brief = decode(raw)
            if brief is None or brief.resolved is not None:
                continue
            yield Candidate(
                consolidate_keys.brief_key(brief),
                brief.created,
                brief.id,
                brief.severity != "info" or brief.has_hold or bool(brief.run_id),
            )


def handoff_candidates(handoffs: Sequence[tuple[Handoff, bool]]) -> Iterator[Candidate]:
    occurrences = Counter(item.id for item, _ in handoffs)
    seen: set[str] = set()
    for item, attributed in handoffs:
        if item.done is not None or item.id in seen:
            continue
        seen.add(item.id)
        yield Candidate(
            consolidate_keys.handoff_key(item),
            item.created,
            item.id,
            bool(item.runs or item.standing or attributed) or occurrences[item.id] != 1,
        )


def paused_divisions(state: Path) -> set[str]:
    return {
        value
        for name in ("paused-divisions.json", "preempted-divisions.json")
        for row in read_json_list(state / name)
        if isinstance(value := row.get("division"), str)
    }
