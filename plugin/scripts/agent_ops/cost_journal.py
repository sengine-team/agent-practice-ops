"""Cost journal."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Iterator


def journal(since: int) -> Iterator[bytes]:
    args = ["journalctl", "--user", "-u", "agent-ops-tick.service", "--no-pager"]
    args.extend(
        ["-o", "json", "--output-fields=MESSAGE", "--since", f"@{since // 1000000}"]
    )
    with subprocess.Popen(args, stdout=subprocess.PIPE) as proc:
        assert proc.stdout is not None
        yield from proc.stdout
        if proc.wait() != 0:
            raise ValueError("tick journal unavailable")


def parse_journal_event(raw: bytes) -> tuple[int, str, str] | None:
    event = loads_object(raw.decode()) if len(raw) <= 16384 else None
    if not event:
        return None
    stamp = str(event.get("__REALTIME_TIMESTAMP", ""))
    cursor = event.get("__CURSOR")
    message = event.get("MESSAGE")
    if len(stamp) > 18 or not stamp.isascii() or not stamp.isdigit():
        return None
    if not isinstance(cursor, str) or not cursor or not isinstance(message, str):
        return None
    return int(stamp), cursor, message
