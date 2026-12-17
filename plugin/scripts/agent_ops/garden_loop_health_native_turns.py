"""Conservative turn outcomes from existing Codex rollout receipts."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from agent_ops.garden_loop_health_io import is_obj, num, parse_object
from agent_ops.garden_loop_health_native_receipts import Interval
from agent_ops.garden_loop_health_turns import Turn

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence


class Session(Protocol):
    @property
    def host(self) -> str: ...
    @property
    def transcript_path(self) -> str: ...
    @property
    def session_key(self) -> str: ...
    @property
    def run_id(self) -> str: ...
    @property
    def unit_id(self) -> str: ...
    @property
    def division(self) -> str: ...
    @property
    def mode(self) -> str: ...


def _event_time(value: object) -> float | None:
    if not isinstance(value, str):
        return num(value)
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _payload(line: str) -> dict[str, object]:
    record = parse_object(line)
    if record is None or record.get("__agent_ops_gap__"):
        return {"type": "gap"}
    row = record.get("payload")
    if not is_obj(row):
        return {}
    if row.get("type") == "task_complete" and num(row.get("completed_at")) is None:
        row["completed_at"] = _event_time(record.get("timestamp"))
    return row


def _completed(lines: Iterable[str]) -> Iterable[tuple[Interval, Mapping[str, object]]]:
    interval: Interval | None = None
    for line in lines:
        row = _payload(line)
        ident = row.get("turn_id")
        match row.get("type"):
            case "task_started":
                interval = Interval(ident) if isinstance(ident, str) else None
            case "gap" | "turn_aborted" | "turn_cancelled":
                interval = None
            case "task_complete":
                if interval is not None and ident == interval.id:
                    yield interval, row
                interval = None
            case _:
                if interval is not None:
                    interval.update(row)


def codex_turns(session: Session, lines: Iterable[str]) -> Iterable[Turn]:
    """Require both turn boundaries and use matched command completion receipts."""
    role = "worker" if session.run_id else "desk"
    subject = (
        ":".join(filter(None, (session.run_id, session.unit_id)))
        if session.run_id
        else session.division
    )
    for interval, row in _completed(lines):
        if (ended := num(row.get("completed_at"))) is None:
            continue
        outcome, check = interval.outcome(role, row.get("last_agent_message"))
        yield Turn(
            f"{session.session_key}/{interval.id}",
            subject,
            role,
            ended,
            outcome,
            subject,
            check,
        )


def native_turns(
    sessions: Sequence[Session], read: Callable[[str], Iterable[str]]
) -> dict[str, list[Turn]]:
    """Read identified worker and standing desk rollouts using bounded input."""
    grouped: dict[str, list[Turn]] = defaultdict(list)
    for session in sessions:
        if (
            session.host != "codex"
            or not session.division
            or not session.transcript_path
        ):
            continue
        if session.run_id or session.mode in ("oversee", "route"):
            grouped[session.division].extend(
                codex_turns(session, read(session.transcript_path))
            )
    return grouped
