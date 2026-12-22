"""Stored handoff data shared by the queue, delivery, and command line."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from agent_ops.handoff_priority import PRIORITIES as PRIORITIES
from agent_ops.handoff_priority import DecisionNotice, parse_notice, parse_priority
from agent_ops.handoff_priority import HandoffPriority as HandoffPriority
from agent_ops.handoff_priority import elevated_prefix as elevated_prefix
from agent_ops.handoff_priority import normalize_priority as normalize_priority
from agent_ops.handoff_priority import priority_badge as priority_badge
from agent_ops.handoff_priority import priority_prefix as priority_prefix
from agent_ops.handoff_priority import priority_rank as priority_rank
from agent_ops.handoff_priority import priority_suffix as priority_suffix
from agent_ops.handoff_priority import resolve_priority as resolve_priority
from agent_ops.json_fields import text_entries
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject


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
    live_hosts: tuple[str, ...] = ()
    live_checks: tuple[str, ...] = ()
    decision_notice: DecisionNotice | None = None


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
    merged_into: str | None = None
    rollout: tuple[str, ...] = ()
    damaged_rollout: dict[str, object] | None = None
    entries: tuple[str, ...] = ()
    """The original message, then each refiled update, when the item was refiled."""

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

    def list_entry(self) -> dict[str, object]:
        row = {"priority": "normal"} | self.to_dict()
        if self.damaged_rollout:
            row["rollout_error"] = "damaged metadata"
        return row

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = asdict(self)
        del data["damaged_rollout"]
        data["runs"] = list(self.runs)
        data["entries"] = list(self.entries)
        for key in ("live_hosts", "live_checks", "rollout"):
            if value := getattr(self, key):
                data[key] = list(value)
            else:
                del data[key]
        for name in (
            "inbox",
            "after_handoff",
            "priority",
            "merged_into",
            "entries",
            "decision_notice",
        ):
            if not data[name]:
                del data[name]
        if self.damaged_rollout:
            data.update(self.damaged_rollout)
        return data


def _opt_float(raw: object) -> float | None:
    return float(raw) if isinstance(raw, (int, float)) else None


def _damaged_rollout(raw: JsonObject) -> dict[str, object] | None:
    """Preserve invalid values when unrelated queue fields change."""
    fields = {
        key: raw[key] for key in ("live_hosts", "live_checks", "rollout") if key in raw
    }
    for values in fields.values():
        if not is_list(values) or not all(
            isinstance(v, str) and v.strip() for v in values
        ):
            return fields
    return None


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
    merged_into = raw.get("merged_into")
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
        priority=parse_priority(raw.get("priority")),
        decision_notice=parse_notice(raw.get("decision_notice")),
        merged_into=merged_into if isinstance(merged_into, str) else None,
        damaged_rollout=_damaged_rollout(raw),
        live_hosts=text_entries(raw.get("live_hosts")),
        live_checks=text_entries(raw.get("live_checks")),
        rollout=text_entries(raw.get("rollout")),
        entries=text_entries(raw.get("entries")),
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
