"""Stored handoff data shared by the queue, delivery, and command line."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject

type HandoffPriority = Literal["urgent", "high", "normal", "low"]
PRIORITIES: tuple[HandoffPriority, ...] = ("urgent", "high", "normal", "low")
_PRIORITY_VALUES: dict[str, HandoffPriority] = {p: p for p in PRIORITIES}
_PRIORITY_RANK: dict[str | None, int] = {p: i for i, p in enumerate(PRIORITIES)}
_PRIORITY_BADGE: dict[str | None, str] = {
    "urgent": "URGENT",
    "high": "HIGH",
    "low": "LOW",
}
_PRIORITY_PREFIX = {k: f"[{v}] " for k, v in _PRIORITY_BADGE.items()}
_PRIORITY_SUFFIX = {k: f" [{v}]" for k, v in _PRIORITY_BADGE.items()}


def normalize_priority(raw: object) -> HandoffPriority:
    return _priority(raw) or "normal"


def priority_rank(priority: str | None) -> int:
    return _PRIORITY_RANK.get(priority, _PRIORITY_RANK["normal"])


def priority_badge(priority: str | None) -> str:
    return _PRIORITY_BADGE.get(priority, "")


def priority_prefix(priority: str | None) -> str:
    return _PRIORITY_PREFIX.get(priority, "")


def elevated_prefix(priority: str | None) -> str:
    return priority_prefix(priority) if priority in ("urgent", "high") else ""


def priority_suffix(priority: str | None) -> str:
    return _PRIORITY_SUFFIX.get(priority, "")


def resolve_priority(args: object) -> HandoffPriority | None:
    return (
        "urgent"
        if getattr(args, "urgent", False)
        else _priority(getattr(args, "priority", ""))
    )


@dataclass(frozen=True)
class HandoffInput:
    division: str
    title: str
    message: str
    repo: str = ""
    run_length: str = ""
    inbox: bool = False
    after_handoff: str = ""
    priority: HandoffPriority | None = None


@dataclass(frozen=True, kw_only=True)
class Handoff(HandoffInput):
    """One queued handoff item stored under ``~/.local/state/agent-ops/handoffs/``."""

    id: str
    created: float
    delivered: float | None = None
    done: float | None = None
    runs: tuple[str, ...] = ()
    reminded: float | None = None
    reminders: int = 0
    escalated: bool = False

    @property
    def status(self) -> str:
        if self.done is not None:
            return "done"
        return "queued" if self.delivered is None else "delivered"

    def matches(self, status: str, *, inbox: bool) -> bool:
        if inbox and (not self.inbox or self.delivered is not None):
            return False
        if status == "pending":
            return self.done is None
        return status == "all" or self.status == status

    @property
    def standing(self) -> bool:
        return bool(self.run_length)

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = asdict(self)
        data["runs"] = list(self.runs)
        for name in ("inbox", "after_handoff", "priority"):
            if not data[name]:
                del data[name]
        return data


def _opt_float(raw: object) -> float | None:
    return float(raw) if isinstance(raw, (int, float)) else None


def _priority(raw: object) -> HandoffPriority | None:
    return _PRIORITY_VALUES.get(raw) if isinstance(raw, str) else None


def decode_handoff(raw: JsonObject) -> Handoff | None:
    hid, div = raw.get("id"), raw.get("division")
    title, msg = raw.get("title"), raw.get("message")
    created = raw.get("created")
    if not (
        isinstance(hid, str)
        and isinstance(div, str)
        and isinstance(title, str)
        and isinstance(msg, str)
        and isinstance(created, (int, float))
    ):
        return None
    repo, length = raw.get("repo"), raw.get("run_length")
    runs, count = raw.get("runs"), raw.get("reminders")
    after = raw.get("after_handoff")
    return Handoff(
        id=hid,
        division=div,
        title=title,
        message=msg,
        created=float(created),
        repo=repo if isinstance(repo, str) else "",
        delivered=_opt_float(raw.get("delivered")),
        done=_opt_float(raw.get("done")),
        run_length=length if isinstance(length, str) else "",
        runs=tuple(r for r in runs if isinstance(r, str)) if is_list(runs) else (),
        reminded=_opt_float(raw.get("reminded")),
        reminders=count
        if isinstance(count, int) and not isinstance(count, bool)
        else 0,
        escalated=raw.get("escalated") is True,
        inbox=raw.get("inbox") is True,
        after_handoff=after if isinstance(after, str) else "",
        priority=_priority(raw.get("priority")),
    )


class DuplicateHandoffError(ValueError):
    """The same ID would identify more than one handoff."""

    def __init__(self, handoff_id: str) -> None:
        super().__init__(f"Duplicate handoff ID {handoff_id}; no handoff was changed.")


def unique_entry(
    entries: Iterable[tuple[Path, Handoff]], handoff_id: str
) -> tuple[Path, Handoff] | None:
    found: tuple[Path, Handoff] | None = None
    for path, item in entries:
        if item.id != handoff_id:
            continue
        if found is not None:
            raise DuplicateHandoffError(handoff_id)
        found = (path, item)
    return found
