"""Deterministic file-backed handoff queue from general oversee to division leaders."""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject


@dataclass(frozen=True)
class HandoffInput:
    """Parameters for queueing one handoff to a division leader."""

    division: str
    title: str
    message: str
    repo: str = ""
    run_length: str = ""


@dataclass(frozen=True)
class Handoff:
    """One queued handoff item stored under ``~/.local/state/agent-ops/handoffs/``."""

    id: str
    division: str
    title: str
    message: str
    created: float
    repo: str = ""
    delivered: float | None = None
    done: float | None = None
    run_length: str = ""
    runs: tuple[str, ...] = ()
    reminded: float | None = None
    reminders: int = 0

    @property
    def standing(self) -> bool:
        """True when the handoff orders building until its ready list is done."""
        return bool(self.run_length)

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "division": self.division,
            "title": self.title,
            "message": self.message,
            "repo": self.repo,
            "created": self.created,
            "delivered": self.delivered,
            "done": self.done,
            "run_length": self.run_length,
            "runs": list(self.runs),
            "reminded": self.reminded,
            "reminders": self.reminders,
        }


def handoffs_dir() -> Path:
    return divisions.state_path() / "handoffs"


def division_file(division: str) -> Path:
    safe = division.replace("/", "_").strip() or "general"
    return handoffs_dir() / f"{safe}.json"


def _opt_float(raw: object) -> float | None:
    return float(raw) if isinstance(raw, (int, float)) else None


def _as_handoff(raw: JsonObject) -> Handoff | None:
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
    )


def read_handoffs(path: Path) -> list[Handoff]:
    return [
        item
        for raw in divisions.read_json_list(path)
        if (item := _as_handoff(raw)) is not None
    ]


def write_handoffs(path: Path, items: list[Handoff]) -> None:
    divisions.write_json_list(path, [item.to_dict() for item in items])


def add_handoff(item: HandoffInput, *, now: float | None = None) -> Handoff:
    """Append a new undelivered handoff to ``item.division``'s queue."""
    moment = time.time() if now is None else now
    loaded = divisions.load_divisions()
    matched = divisions.find_division(item.division, loaded)
    canonical = matched.name if matched is not None else item.division.strip()
    created = Handoff(
        id=divisions.make_id("h", moment),
        division=canonical,
        title=item.title.strip(),
        message=item.message.strip(),
        created=moment,
        repo=item.repo.strip(),
        run_length=item.run_length.strip(),
    )
    target = division_file(canonical)
    with divisions.file_lock(target):
        existing = read_handoffs(target)
        existing.append(created)
        write_handoffs(target, existing)
    return created


def list_handoffs(
    division: str | None = None, *, include_done: bool = False
) -> list[Handoff]:
    """Return queued handoffs across all divisions or one division."""
    folder = handoffs_dir()
    if not folder.is_dir():
        return []
    found: list[Handoff] = []
    for path in sorted(folder.glob("*.json")):
        for item in read_handoffs(path):
            if division and item.division != division:
                continue
            if not include_done and item.done is not None:
                continue
            found.append(item)
    found.sort(key=lambda h: h.created)
    return found


def update_handoff(
    handoff_id: str, change: Callable[[Handoff], Handoff]
) -> Handoff | None:
    """Apply ``change`` to ``handoff_id`` under its division lock; return the result."""
    folder = handoffs_dir()
    if not folder.is_dir():
        return None
    for path in sorted(folder.glob("*.json")):
        with divisions.file_lock(path):
            items = read_handoffs(path)
            for idx, item in enumerate(items):
                if item.id != handoff_id:
                    continue
                items[idx] = change(item)
                write_handoffs(path, items)
                return items[idx]
    return None


def find_handoff(handoff_id: str) -> Handoff | None:
    """Return ``handoff_id`` from any division's queue, done or not."""
    return next(
        (h for h in list_handoffs(include_done=True) if h.id == handoff_id), None
    )


def mark_done(handoff_id: str, *, now: float | None = None) -> Handoff | None:
    """Mark ``handoff_id`` completed and return the updated record."""
    moment = time.time() if now is None else now
    return update_handoff(
        handoff_id,
        lambda item: replace(item, delivered=item.delivered or moment, done=moment),
    )


def link_run(handoff_id: str, run_id: str) -> Handoff | None:
    """Record ``run_id`` as a run started for ``handoff_id``; reset its reminders."""
    return update_handoff(
        handoff_id,
        lambda item: replace(
            item,
            runs=(*item.runs, run_id) if run_id not in item.runs else item.runs,
            reminders=0,
        ),
    )
