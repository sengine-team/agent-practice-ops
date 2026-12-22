"""Parse, rank and display handoff priorities."""

from __future__ import annotations

from typing import Literal

type DecisionNotice = Literal["inspection", "review", "owner-answer"]
_NOTICES: dict[str, DecisionNotice] = {
    "inspection": "inspection",
    "owner-answer": "owner-answer",
    "review": "review",
}


def parse_notice(raw: object) -> DecisionNotice | None:
    return _NOTICES.get(raw) if isinstance(raw, str) else None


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
    return parse_priority(raw) or "normal"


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
        else parse_priority(getattr(args, "priority", ""))
    )


def parse_priority(raw: object) -> HandoffPriority | None:
    return _PRIORITY_VALUES.get(raw) if isinstance(raw, str) else None
