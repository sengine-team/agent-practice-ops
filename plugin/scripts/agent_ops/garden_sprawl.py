"""Turn Sprawl debt into stable, read-only refactor handoff payloads."""

from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Literal

from agent_ops import garden_sprawl_inputs
from agent_ops.garden_sprawl_inputs import check_findings as check_findings

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

type Priority = Literal["low", "normal", "high"]
type DebtKind = Literal["accepted", "accepted-cap", "redesign-due"]

_CONFIG = "agent-practice-sprawl.toml"
_NORMAL_DAYS = 14
_HIGH_DAYS = 7


@dataclass(frozen=True)
class RefactorHandoff:
    """The owning division can upsert this payload by its deduplication key."""

    division: str
    repo: str
    dedup_key: str
    priority: Priority
    kind: DebtKind
    title: str
    message: str


@dataclass(frozen=True)
class _Debt:
    kind: DebtKind
    subject: tuple[str, ...]
    priority: Priority
    title: str
    message: str


def _expiry_priority(expires: date | None, today: date) -> Priority:
    if expires is None:
        return "low"
    days = (expires - today).days
    if days <= _HIGH_DAYS:
        return "high"
    return "normal" if days <= _NORMAL_DAYS else "low"


def _accepted_debt(
    section: str, identity: str, entry: dict[str, object], today: date
) -> _Debt | None:
    accepted, expiry = entry.get("accepted"), entry.get("expires")
    reason = entry.get("reason")
    if not isinstance(accepted, str) and not (
        isinstance(expiry, str) and isinstance(reason, str) and reason.strip()
    ):
        return None
    expires = date.fromisoformat(expiry) if isinstance(expiry, str) else None
    timing = (
        f"Recorded expiry: {expires.isoformat()}."
        if expires
        else "No expiry is recorded."
    )
    context = f" Acceptance reason: {reason}" if isinstance(reason, str) else ""
    return _Debt(
        "accepted",
        (section, identity),
        _expiry_priority(expires, today),
        f"Refactor accepted Sprawl entry {section}/{identity}",
        f"Resolve {section}/{identity} and retire its acceptance in {garden_sprawl_inputs.BASELINE_PATH}. {timing}{context}",
    )


def _cap_debt(count: int, cap: int) -> _Debt | None:
    if not count or (count * 5 < cap * 4 and cap - count > 2):
        return None
    return _Debt(
        "accepted-cap",
        (),
        "high" if count >= cap else "normal",
        "Free Sprawl accepted-entry capacity",
        f"The baseline uses {count} of {cap} accepted-entry slots. "
        "Plan a bounded refactor that retires accepted regressions and frees capacity.",
    )


def _baseline_debts(repo: Path, cap: int, today: date) -> Iterator[_Debt]:
    count = 0
    for section, raw in sorted(garden_sprawl_inputs.baseline_sections(repo).items()):
        for identity, row in sorted(garden_sprawl_inputs.table(raw, section).items()):
            entry = garden_sprawl_inputs.table(row, f"{section}/{identity}")
            if section != "exceptions" and isinstance(entry.get("accepted"), str):
                count += 1
            if debt := _accepted_debt(section, identity, entry, today):
                yield debt
    if debt := _cap_debt(count, cap):
        yield debt


def _redesign_debts(config: dict[str, object], check_json: str) -> Iterator[_Debt]:
    due = garden_sprawl_inputs.redesigns(config, check_json)
    for module, detail in sorted(due.items()):
        yield _Debt(
            "redesign-due",
            (module,),
            "high",
            f"Redesign Sprawl module {module}",
            f"Plan a bounded refactor for {module}. Sprawl reports: {detail}",
        )


def _render(division: str, repo: str, debt: _Debt) -> RefactorHandoff:
    identity = json.dumps((division, repo, debt.kind, *debt.subject))
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return RefactorHandoff(
        division,
        repo,
        f"garden-sprawl-{key}",
        debt.priority,
        debt.kind,
        debt.title,
        debt.message,
    )


def refactor_handoffs(
    repo: Path, *, division: str, today: date, check_json: str | None
) -> tuple[RefactorHandoff, ...]:
    """Read a canonical repo and an optional `check --no-update --format json` report.

    The caller supplies the owning division and the scan date. Use None when
    the Sprawl report is unavailable to scan only the checked-in debt. Read
    errors and malformed document shapes propagate so callers can report failures.
    Dated grants with a reason also produce handoffs. Only entries with an
    explicit acceptance marker count toward Sprawl's cap.
    """
    try:
        config = tomllib.loads((repo / _CONFIG).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    debts = list(
        _baseline_debts(repo, garden_sprawl_inputs.accepted_cap(config), today)
    )
    if check_json is not None:
        debts.extend(_redesign_debts(config, check_json))
    root = str(repo.resolve())
    return tuple(_render(division, root, debt) for debt in debts)
