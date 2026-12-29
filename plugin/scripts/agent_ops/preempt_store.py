"""Durable locked ledger of active priority preemptions."""

from __future__ import annotations

import fcntl
import json
import os
import secrets
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING, cast

from agent_ops.preempt_codec import (
    PreemptedDispatch as PreemptedDispatch,
)
from agent_ops.preempt_codec import (
    PreemptedRun as PreemptedRun,
)
from agent_ops.preempt_codec import (
    PreemptionRecord as PreemptionRecord,
)
from agent_ops.preempt_codec import as_map, decode_record
from agent_ops.state_reads import StateReadError, read_json_list_strict

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Generator, Sequence

STORE = "preemptions.json"


def store_path() -> Path:
    """Return ``<state>/preemptions.json`` under the Agent Ops state directory."""
    override = os.environ.get("AGENT_OPS_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser() / STORE
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / "agent-ops" / STORE


@contextmanager
def _locked(path: Path) -> Generator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.with_suffix(".json.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _records_for_write(path: Path) -> list[PreemptionRecord]:
    rows = read_json_list_strict(path)
    return [rec for row in rows if (rec := decode_record(row)) is not None]


def require_readable() -> None:
    """Raise before a change that the ledger or a pause store would have to record."""
    _ = _records_for_write(store_path())
    for name in ("paused-divisions.json", "preempted-divisions.json"):
        _ = read_json_list_strict(store_path().with_name(name))


def _read_records(path: Path) -> list[PreemptionRecord]:
    if not path.is_file():
        return []
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    rows = [m for item in cast("list[object]", parsed) if (m := as_map(item))]
    return [rec for row in rows if (rec := decode_record(row)) is not None]


def _save_records(path: Path, records: Sequence[PreemptionRecord]) -> None:
    staging = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}")
    payload = json.dumps([asdict(rec) for rec in records], indent=2) + "\n"
    try:
        _ = staging.write_text(payload, encoding="utf-8")
        _ = staging.replace(path)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise


def load_records() -> list[PreemptionRecord]:
    """Read active preemption records; missing or unreadable store returns empty."""
    return _read_records(store_path())


@contextmanager
def lifecycle_lock() -> Generator[None]:
    """Serialize applying and lifting holds independently of ledger updates."""
    with _locked(store_path().with_name("preemption-lifecycle.json")):
        yield


def append_record(record: PreemptionRecord) -> tuple[PreemptionRecord, bool]:
    """Append ``record`` under lock, deduplicating by nonempty ``trigger_id``."""
    path = store_path()
    with _locked(path):
        current = _records_for_write(path)
        if record.trigger_id:
            existing = next(
                (rec for rec in current if rec.trigger_id == record.trigger_id), None
            )
            if existing is not None:
                return existing, False
        _save_records(path, [*current, record])
    return record, True


def bind_dispatch_id(trigger_id: str, dispatch_id: str) -> bool:
    """Attach a launched ``dispatch_id`` to active records for ``trigger_id``."""
    path = store_path()
    if not trigger_id or not dispatch_id or not path.is_file():
        return False
    with _locked(path):
        try:
            current = _records_for_write(path)
        except StateReadError as exc:
            # The dispatch already launched, so report rather than fail it.
            import logging

            logging.getLogger(__name__).error("%s", exc)
            return False
        updated = [
            replace(rec, dispatch_id=dispatch_id)
            if rec.trigger_id == trigger_id
            else rec
            for rec in current
        ]
        changed = updated != current
        if changed:
            _save_records(path, updated)
    return changed


def pop_matching(
    select: Callable[[Sequence[PreemptionRecord]], Collection[str]],
) -> tuple[list[PreemptionRecord], list[PreemptionRecord]]:
    """Select and remove records atomically under the preemption store lock."""
    path = store_path()
    if not path.is_file():
        return [], []
    with _locked(path):
        current = _records_for_write(path)
        chosen = frozenset(select(current))
        if not chosen:
            return [], current
        removed = [rec for rec in current if rec.id in chosen]
        remaining = [rec for rec in current if rec.id not in chosen]
        if removed:
            _save_records(path, remaining)
    return removed, remaining
