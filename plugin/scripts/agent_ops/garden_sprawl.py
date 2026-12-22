"""Summarize Sprawl debt in one stable refactor handoff per repository."""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Literal, cast

from agent_ops import garden_sprawl_inputs
from agent_ops.garden_sprawl_inputs import check_findings as check_findings

if TYPE_CHECKING:
    from pathlib import Path

type Priority = Literal["low", "normal", "high"]

_CONFIG = "agent-practice-sprawl.toml"
CHECK_SECONDS = 45.0
_SPRAWL_STAGES = ("graph", "reuse")
_NORMAL_DAYS = 14
_HIGH_DAYS = 7
_TOP_ITEMS = 5
_PRIORITY_ORDER: tuple[Priority, ...] = ("low", "normal", "high")


@dataclass(frozen=True)
class RuleDebt:
    """One debt rule's finding in one repository."""

    rule: str
    priority: Priority
    text: str


@dataclass(frozen=True)
class RefactorHandoff:
    """A repository's refactor intake.

    ``dedup_key`` is the path key that records filed before rule grouping use.
    """

    dedup_key: str
    priority: Priority
    title: str
    message: str
    checkout: Path
    rules: tuple[RuleDebt, ...]
    redesign_known: bool


@dataclass(frozen=True)
class _Acceptance:
    name: str
    expires: date | None
    reason: str

    def describe(self) -> str:
        timing = (
            f" Recorded expiry: {self.expires.isoformat()}."
            if self.expires
            else " No expiry is recorded."
        )
        context = f" Acceptance reason: {self.reason}" if self.reason else ""
        return f"{self.name}.{timing}{context}"


def sprawl_seconds(repo: Path) -> float:
    """Return the Sprawl budget: the slowest stage the repo configures, at least 45s."""
    try:
        data = tomllib.loads((repo / _CONFIG).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return CHECK_SECONDS
    stages: list[float] = []
    for name in _SPRAWL_STAGES:
        table: object = data.get(name)
        seconds: object = (
            cast("dict[str, object]", table).get("timeout_seconds")
            if isinstance(table, dict)
            else None
        )
        if isinstance(seconds, int | float) and not isinstance(seconds, bool):
            stages.append(float(seconds))
    return max([CHECK_SECONDS, *stages])


def _expiry_priority(expires: date | None, today: date) -> Priority:
    if expires is None:
        return "low"
    days = (expires - today).days
    if days <= _HIGH_DAYS:
        return "high"
    return "normal" if days <= _NORMAL_DAYS else "low"


def _acceptance(
    name: str, entry: dict[str, object], accepted: bool
) -> _Acceptance | None:
    expiry, reason = entry.get("expires"), entry.get("reason")
    if not accepted and not (
        isinstance(expiry, str) and isinstance(reason, str) and reason.strip()
    ):
        return None
    return _Acceptance(
        name,
        date.fromisoformat(expiry) if isinstance(expiry, str) else None,
        reason if isinstance(reason, str) else "",
    )


def _baseline(repo: Path) -> tuple[list[_Acceptance], int]:
    items: list[_Acceptance] = []
    count = 0
    for section, raw in garden_sprawl_inputs.baseline_sections(repo).items():
        for identity, row in garden_sprawl_inputs.table(raw, section).items():
            name = f"{section}/{identity}"
            entry = garden_sprawl_inputs.table(row, name)
            accepted = isinstance(entry.get("accepted"), str)
            count += section != "exceptions" and accepted
            if item := _acceptance(name, entry, accepted):
                items.append(item)
    items.sort(
        key=lambda item: (item.expires is None, item.expires or date.max, item.name)
    )
    return items, count


def _cap_pressure(count: int, cap: int) -> tuple[Priority, str]:
    if count and count >= cap:
        return "high", "at or over the cap"
    if count and (count * 5 >= cap * 4 or cap - count <= 2):
        return "normal", "near the cap"
    return "low", "below the pressure threshold"


def _redesign_summary(due: dict[str, str] | None) -> str:
    if due is None:
        return "Pending redesigns: unavailable (no Sprawl check report)."
    summary = f"Pending redesigns: {len(due)}."
    top = [f"{module}: {detail}" for module, detail in sorted(due.items())[:_TOP_ITEMS]]
    return f"{summary} Top items: {' | '.join(top)}" if top else summary


def refactor_handoff(
    repo: Path,
    *,
    today: date,
    check_json: str | None,
    canonical: Path | None = None,
    keep_cleared: bool = False,
) -> RefactorHandoff | None:
    """Summarize the baseline and any redesign findings for a canonical repo.

    ``canonical`` is the main checkout that keys the handoff, so a linked
    worktree shares its repository's handoff.
    """
    try:
        config = tomllib.loads((repo / _CONFIG).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    cap = garden_sprawl_inputs.accepted_cap(config)
    accepted, used = _baseline(repo)
    due = (
        garden_sprawl_inputs.redesigns(config, check_json)
        if check_json is not None
        else None
    )
    if not accepted and not due and not keep_cleared:
        return None

    cap_priority, pressure = _cap_pressure(used, cap)
    expiry_priority = (
        _expiry_priority(accepted[0].expires, today) if accepted else "low"
    )
    priority: Priority = (
        "high"
        if due
        else max((cap_priority, expiry_priority), key=_PRIORITY_ORDER.index)
    )
    baseline = f"Accepted baseline entries: {len(accepted)}."
    if accepted:
        top = " | ".join(item.describe() for item in accepted[:_TOP_ITEMS])
        baseline += f" Earliest expiries in {garden_sprawl_inputs.BASELINE_PATH}: {top}"
    capacity = f"Cap pressure: {used} of {cap} accepted-entry slots used ({pressure})."
    key_path = (canonical or repo).resolve()
    key = hashlib.sha256(str(key_path).encode("utf-8")).hexdigest()
    redesign = _redesign_summary(due)
    found: tuple[tuple[str, Priority, str, object], ...] = (
        ("accepted-debt", expiry_priority, baseline, accepted),
        ("cap-pressure", cap_priority, capacity, cap_priority != "low"),
        ("redesign-due", "high", redesign, due),
    )
    return RefactorHandoff(
        f"garden-sprawl-{key}",
        priority,
        f"Refactor Sprawl debt in {repo.name}",
        f"{capacity} {baseline} {redesign}",
        key_path,
        tuple(RuleDebt(rule, rank, text) for rule, rank, text, on in found if on),
        due is not None,
    )
