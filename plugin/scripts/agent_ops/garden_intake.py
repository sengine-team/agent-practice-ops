"""Read Intake request rows once per checkout and render a division backlog."""

from __future__ import annotations

import os
import re
import time
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from agent_ops.commands import deadline_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops.commands import CommandResult

type Run = Callable[[Sequence[str], Path | None], CommandResult]


class Request(NamedTuple):
    key: str
    title: str
    source: str
    days: int | None


def _age(raw: object, today: date) -> int | None:
    if not isinstance(raw, str):
        return None
    try:
        filed = date.fromisoformat(raw)
    except ValueError:
        return None
    if filed > today or filed.isoformat() != raw:
        return None
    return (today - filed).days


def _request(row: object, today: date) -> Request | None:
    if not isinstance(row, JsonObject):
        raise ValueError("invalid Intake request row")
    if row.get("kind") != "request" or not re.match(
        r"^proposed(?:[ (,:-]|$)", str(row.get("request_state")).strip().lower()
    ):
        return None
    key = row.get("id")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("missing Intake request ID")
    days = _age(row.get("filing_date"), today)
    if days is not None and days < 7:
        return None
    return Request(
        key, str(row.get("doc_title") or key), str(row.get("location") or ""), days
    )


def scan(repo: Path, today: date, run: Run) -> list[Request] | str:
    """Keep errors attributable. A failed checkout must not look empty."""
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    wrapper = (
        data / "agent-practices/agent-practice-intake/current/plugin/scripts/intake-cli"
    )
    cmd = [
        "uv",
        "run",
        "--no-project",
        "--with",
        "jsonschema",
        "--with",
        "pyyaml",
        "python",
        str(wrapper),
        "ready",
        "--repo",
        str(repo),
        "--json",
    ]
    bounded = deadline_runner(run, time.monotonic() + 15, label="Intake ready")
    try:
        result = bounded(cmd, None)
        if result.returncode:
            return (
                result.stderr or result.stdout
            ).strip() or f"exit {result.returncode}"
        payload = loads_object(result.stdout)
        rows = payload.get("proposed_requests") if payload else None
        if not is_list(rows):
            return "missing proposed_requests in Intake ready JSON"
        return [item for row in rows if (item := _request(row, today))]
    except (ValueError, OSError) as exc:
        return str(exc)
