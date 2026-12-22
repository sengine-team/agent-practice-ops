"""Ready-work acknowledgment evidence: the cited IDs and what proves them."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterator
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject


from agent_ops.guard_dispatch_evidence import EvidenceError as EvidenceError
from agent_ops.guard_dispatch_evidence import changed_files as changed_files
from agent_ops.guard_dispatch_evidence import names as names
from agent_ops.guard_dispatch_evidence import task_text as task_text
from agent_ops.guard_dispatch_evidence import token as token


@dataclass(frozen=True)
class AckEvidence:
    """The dispatches and holds a leader cites with ``handoff ack``."""

    dispatched: tuple[str, ...] = ()
    holds: tuple[str, ...] = ()


NO_EVIDENCE = AckEvidence()


def add_ack_flags(cmd: argparse.ArgumentParser) -> None:
    """Add the repeatable ``--dispatched`` and ``--hold`` flags to ``handoff ack``."""
    for flag in ("--dispatched", "--hold"):
        _ = cmd.add_argument(
            flag,
            action="append",
            default=[],
            metavar="ID",
            help=f"ready-work evidence: a {flag[2:]} ID covering listed items",
        )


def evidence_from(args: argparse.Namespace) -> AckEvidence:
    """The ``--dispatched`` and ``--hold`` IDs cited on the command line."""
    raw = (getattr(args, "dispatched", None) or (), getattr(args, "hold", None) or ())
    return AckEvidence(*(tuple(map(str, ids)) for ids in raw))


def detail_list(detail: str, label: str) -> list[str]:
    """The values on the ``<label>:`` line of a hold's detail."""
    for line in detail.splitlines():
        name, sep, rest = line.partition(":")
        if sep and name.strip().lower() == label:
            return [v for v in re.split(r"[\s,]+", rest) if v]
    return []


def _ledger_rows(state: Path, folder: str, safe: str) -> Iterator[JsonObject]:
    from agent_ops.handoff_journal import read_queue
    from agent_ops.jsontypes import loads_object

    try:
        yield from read_queue(state / folder / f"{safe}.json")
    except ValueError as exc:
        raise EvidenceError(str(exc)) from exc
    archive = state / "archive" / folder / f"{safe}.jsonl"
    try:
        stream = archive.open(encoding="utf-8")
    except FileNotFoundError:
        return
    with stream:
        for line in stream:
            if not line.strip():
                continue
            entry = loads_object(line)
            if entry is None:
                raise EvidenceError(f"Invalid {folder} archive")
            yield entry


def _valid_stamp(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
        and value > 0
    )


def _closed(division: str, state: Path, folder: str, stamp: str) -> frozenset[str]:
    """Never let archived evidence cover an open, ambiguous or malformed live row."""
    from agent_ops.brief_records import brief_from_json
    from agent_ops.handoff_records import decode_handoff

    safe = division.replace("/", "_").strip() or "general"
    complete: set[str] = set()
    seen: set[str] = set()
    for row in _ledger_rows(state, folder, safe):
        key = row.get("id")
        if not isinstance(key, str) or not key:
            raise EvidenceError(f"Missing {folder} ID")
        value = row.get(stamp)
        source = decode_handoff(row) if folder == "handoffs" else brief_from_json(row)
        live = not row.get("inbox") and not row.get("merged_into")
        if (
            key not in seen
            and source
            and source.division == division
            and live
            and _valid_stamp(value)
        ):
            complete.add(key)
        else:
            complete.discard(key)
        seen.add(key)
    return frozenset(complete)


def done_handoffs(division: str, state: Path) -> frozenset[str]:
    return _closed(division, state, "handoffs", "done")


def resolved_briefs(division: str, state: Path) -> frozenset[str]:
    return _closed(division, state, "briefs", "resolved")
