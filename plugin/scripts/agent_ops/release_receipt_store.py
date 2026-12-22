"""Release receipt store."""

from __future__ import annotations

import fcntl
import os
import time
import tomllib
import uuid
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, cast

from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.release_bundle import digest, encode, persist

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import BinaryIO


EXAMPLE_PROFILES = {
    "server": "inventory-first",
    "laptop-2": "legacy-copy",
    "laptop": "snapshot-without-bundle",
    "workstation": "full-providers",
}


def profiles() -> Mapping[str, str]:
    """Release hosts in rollout order, each with its install layout.

    ``[release_hosts]`` in the user's ``config.toml`` replaces the example
    hosts. An unusable table leaves them in place, so no real host qualifies.
    """
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    source = base / "agent-ops/config.toml"
    try:
        return _configured(source, source.stat().st_mtime_ns)
    except (OSError, ValueError):
        return EXAMPLE_PROFILES


@lru_cache(maxsize=4)
def _configured(source: Path, _changed: int) -> Mapping[str, str]:
    raw: object = tomllib.loads(source.read_text("utf-8")).get("release_hosts")
    if not isinstance(raw, dict) or not raw:
        return EXAMPLE_PROFILES
    layouts = frozenset(EXAMPLE_PROFILES.values())
    found = {str(k): str(v) for k, v in cast("dict[object, object]", raw).items()}
    if not layouts.issuperset(found.values()):
        raise ValueError("unknown release host layout")
    return found


def hosts(name: str) -> tuple[str, ...]:
    if name == "all":
        return tuple(profiles())
    if name not in profiles():
        raise ValueError("unknown release host")
    return (name,)


class Receipt(NamedTuple):
    host: str
    step: str
    result: str
    attempt: str


def record(state: Path, receipt: Receipt, details: JsonObject) -> JsonObject:
    host, step, result, attempt = receipt
    profile = profiles()[host]
    directory = state / "outbox" / host
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        events = sorted(directory.glob("*.json"))
        seq = int(events[-1].stem) + 1 if events else 1
        event = JsonObject(details)
        event.update(
            host=host,
            profile=profile,
            seq=seq,
            event=uuid.uuid4().hex,
            attempt=attempt,
            step=step,
            result=result,
            operator=os.getuid(),
            timestamp=time.time(),
        )
        persist(directory / f"{seq:020}.json", encode(event))
        return event


def _decode(data: bytes) -> JsonObject:
    event = loads_object(data.decode())
    if (
        not event
        or event["host"] not in profiles()
        or not isinstance(event["event"], str)
        or type(event["seq"]) is not int
        or encode(event) != data
    ):
        raise ValueError("malformed release receipt")
    return event


def _sync_outbox(state: Path, stream: BinaryIO, rows: list[JsonObject]) -> None:
    known = {digest(encode(r)) for r in rows}
    for host in profiles():
        for path in sorted((state / "outbox" / host).glob("*.json")):
            raw = path.read_bytes()
            checksum = digest(raw)
            if checksum in known:
                continue
            event = _decode(raw)
            if event["host"] != host or path.stem != f"{event['seq']:020}":
                raise ValueError("misfiled receipt")
            _ = stream.write(raw)
            rows.append(event)
            known.add(checksum)


def read(state: Path, *, sync: bool) -> list[JsonObject]:
    ledger = state / "ledger.jsonl"
    if not sync and not ledger.exists():
        return []
    if sync:
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with ledger.open("a+b" if sync else "rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX if sync else fcntl.LOCK_SH)
        _ = stream.seek(0)
        rows = [_decode(line) for line in stream]
        if sync:
            _sync_outbox(state, stream, rows)
            stream.flush()
            os.fsync(stream.fileno())
        return rows


def snapshot(state: Path) -> list[JsonObject]:
    """Include unsynced pending attempts without modifying the receipt ledger."""
    rows = read(state, sync=False)
    known = {digest(encode(row)) for row in rows}
    for host in profiles():
        for path in sorted((state / "outbox" / host).glob("*.json")):
            data = path.read_bytes()
            if digest(data) in known:
                continue
            event = _decode(data)
            if event["host"] != host or path.stem != f"{event['seq']:020}":
                raise ValueError("misfiled receipt")
            rows.append(event)
    return rows
