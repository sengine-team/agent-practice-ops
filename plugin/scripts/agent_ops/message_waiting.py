"""Which held messages a busy local worker has not read, and the notice about them.

``messages/waiting/<dispatch-id>.json`` maps each message ID to whether its worker
has been told of it. The hook reads this one file after a tool call and never scans
the message folder. The list can name closed messages, so every reader checks the
message itself.

Nobody may take a message's send lock while holding the lock here: a sender takes
them in the other order.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import re
import tomllib
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import paths
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Mapping
    from pathlib import Path

_ID = re.compile(r"[A-Za-z0-9][\w-]*", re.ASCII)
_OPEN = frozenset({"pending", "held"})


def _messages(root: Path | None) -> Path:
    return (root or paths.state_dir()) / "messages"


def waiting_file(dispatch_id: str, root: Path | None = None) -> Path:
    if not _ID.fullmatch(dispatch_id):
        raise ValueError(f"not a dispatch ID: {dispatch_id!r}")
    return _messages(root) / "waiting" / f"{dispatch_id}.json"


def _read(path: Path) -> dict[str, bool]:
    """Message ID to whether it was announced; ValueError when damaged."""
    try:
        raw = loads_object(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if raw is None:
        raise ValueError(f"{path} is not a JSON object")
    found = {key: value for key, value in raw.items() if isinstance(value, bool)}
    if len(found) != len(raw) or not all(map(_ID.fullmatch, found)):
        raise ValueError(f"{path} holds an unexpected entry")
    return found


def _write(path: Path, listed: Mapping[str, bool]) -> None:
    from agent_ops.divisions_io import atomic_write

    if listed:
        atomic_write(path, json.dumps(listed, separators=(",", ":")) + "\n")
    else:
        path.unlink(missing_ok=True)


def _mendable(path: Path) -> dict[str, bool]:
    """The list, or an empty one in place of a damaged file."""
    try:
        return _read(path)
    except ValueError:
        return {}


def add(dispatch_id: str, message_id: str, root: Path | None = None) -> None:
    """List a held message; one already listed keeps its announced mark."""
    from agent_ops.divisions_io import file_lock

    path = waiting_file(dispatch_id, root)
    with file_lock(path):
        listed = _mendable(path)
        if message_id not in listed:
            _write(path, {**listed, message_id: False})


def drop(
    dispatch_id: str, message_ids: Iterable[str], root: Path | None = None
) -> None:
    from agent_ops.divisions_io import file_lock

    path = waiting_file(dispatch_id, root)
    gone = set(message_ids)
    with file_lock(path):
        listed = _mendable(path)
        _write(path, {key: told for key, told in listed.items() if key not in gone})


def listed(dispatch_id: str, root: Path | None = None) -> tuple[str, ...]:
    return tuple(_read(waiting_file(dispatch_id, root)))


@contextlib.contextmanager
def _try_lock(path: Path) -> Generator[bool]:
    """The lock ``file_lock`` takes, tried once without waiting."""
    with path.with_name(f"{path.name}.lock").open("a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True  # closing the file releases the lock


def _enabled() -> bool:
    try:
        parsed = tomllib.loads(paths.host_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    table: object = parsed.get("message")
    return _is_table(table) and table.get("mid_task_notice") is True


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _record(message_id: str, root: Path | None) -> JsonObject | None:
    """The stored message, empty when missing or damaged; None when unreadable now."""
    try:
        text = (_messages(root) / f"{message_id}.json").read_text(encoding="utf-8")
    except (FileNotFoundError, ValueError):
        return JsonObject()
    except OSError:
        return None
    return loads_object(text) or JsonObject()


def _announce(path: Path, root: Path | None) -> int:
    """Mark new messages as announced; how many wait now, or 0 with none new."""
    try:
        told = _read(path)
    except ValueError:
        path.unlink(missing_ok=True)
        raise
    records = {key: _record(key, root) for key in told}
    still = {
        key: mark
        for key, mark in told.items()
        if (rec := records[key]) is None or rec.get("state") in _OPEN
    }
    # An uncertain one may already be on the worker's screen.
    ready = [
        key
        for key in still
        if (rec := records[key]) is not None and rec.get("status") != "uncertain"
    ]
    fresh = [key for key in ready if not still[key]]
    after = {**still, **dict.fromkeys(fresh, True)}
    if after != told:
        _write(path, after)
    return len(ready) if fresh else 0


def notice(dispatch_id: str, root: Path | None = None) -> str:
    """One line when a message is waiting that this worker was not told of, else ''.

    The line carries no subject, body or sender: those are untrusted peer text.
    A damaged list is removed and raises ValueError, so it is reported once. Its
    messages are still typed in when the worker is idle.
    """
    path = waiting_file(dispatch_id, root)
    if not path.is_file() or not _enabled():
        return ""
    with _try_lock(path) as locked:
        count = _announce(path, root) if locked else 0
    if not count:
        return ""
    if count == 1:
        return "1 Agent Ops message is waiting. Read it with: agent-ops message read"
    return (
        f"{count} Agent Ops messages are waiting. "
        "Read them with: agent-ops message read"
    )
