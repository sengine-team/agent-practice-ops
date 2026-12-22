"""Parse completion JSONL rows and group raw counts for the audit window."""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
from typing import TYPE_CHECKING

from agent_ops.routing_baseline_capture import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


def string(value: object) -> str:
    return value if isinstance(value, str) else ""


def unsigned(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


@dataclass
class RawGroup:
    rows: int = 0
    runs: set[str] = field(default_factory=set)
    sessions: set[str] = field(default_factory=set)
    missing_runs: int = 0
    missing_sessions: int = 0

    def add(self, run: str, session: str) -> None:
        self.rows += 1
        if run:
            self.runs.add(run)
        else:
            self.missing_runs += 1
        if session:
            self.sessions.add(session)
        else:
            self.missing_sessions += 1

    def counts(self) -> dict[str, int]:
        return {
            "rows": self.rows,
            "distinct_runs": len(self.runs),
            "distinct_sessions": len(self.sessions),
            "missing_run_ids": self.missing_runs,
            "missing_session_keys": self.missing_sessions,
        }


@dataclass(frozen=True, kw_only=True)
class Completion:
    timestamp: float
    host: str
    session_key: str
    kind: str
    mode: str
    run_id: str
    unit_id: str
    session_id: str
    cumulative: int | None
    line_digest: str


def _decode(line: bytes) -> Completion | None:
    raw: object
    try:
        raw = json.loads(line, object_pairs_hook=JsonObject)
    except (ValueError, RecursionError):
        return None
    if not isinstance(raw, JsonObject):
        return None
    timestamp = raw.get("updated_at")
    if not isinstance(timestamp, (int, float)) or isinstance(timestamp, bool):
        return None
    if isinstance(timestamp, float) and not math.isfinite(timestamp):
        return None
    cumulative = raw.get("cumulative")
    tokens = None
    if isinstance(cumulative, JsonObject):
        inp = unsigned(cumulative.get("total_input"))
        out = unsigned(cumulative.get("output"))
        if inp is not None and out is not None:
            tokens = inp + out
    return Completion(
        timestamp=timestamp,
        host=string(raw.get("host")),
        session_key=string(raw.get("session_key")),
        kind=string(raw.get("completed_kind")),
        mode=string(raw.get("mode")),
        run_id=string(raw.get("run_id")),
        unit_id=string(raw.get("unit_id")),
        session_id=string(raw.get("session_id")),
        cumulative=tokens,
        line_digest=sha256(line).hexdigest(),
    )


def completion_report(
    path: Path, window: tuple[int, int]
) -> tuple[dict[str, object], dict[str, list[Completion]]]:
    raw: defaultdict[tuple[str, str], RawGroup] = defaultdict(RawGroup)
    observations: defaultdict[str, list[Completion]] = defaultdict(list)
    unknown: Counter[str] = Counter()
    with path.open("rb") as lines:
        for line in lines:
            row = _decode(line)
            if row is None:
                unknown["malformed_or_missing_time"] += 1
            elif window[0] <= row.timestamp < window[1]:
                raw[row.kind, row.mode].add(row.run_id, row.session_key)
                if not row.session_key:
                    unknown["missing_session_key"] += 1
                else:
                    observations[row.session_key].append(row)
    return (
        {
            "groups": [
                {"kind": key[0], "mode": key[1], **value.counts()}
                for key, value in sorted(raw.items())
            ],
            "unknown": dict(unknown),
        },
        dict(observations),
    )
