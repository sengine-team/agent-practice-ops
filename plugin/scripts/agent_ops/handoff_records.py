"""Stored handoff data shared by the queue, delivery, and command line."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from agent_ops.jsontypes import JsonObject


@dataclass(frozen=True)
class HandoffInput:
    """Parameters for queueing one handoff to a division leader."""

    division: str
    title: str
    message: str
    repo: str = ""
    run_length: str = ""
    inbox: bool = False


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
    inbox: bool = False

    @property
    def standing(self) -> bool:
        """True when the handoff orders building until its ready list is done."""
        return bool(self.run_length)

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = asdict(self)
        data["runs"] = list(self.runs)
        if not self.inbox:
            del data["inbox"]
        return data


def _opt_float(raw: object) -> float | None:
    return float(raw) if isinstance(raw, (int, float)) else None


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
        inbox=raw.get("inbox") is True,
    )
