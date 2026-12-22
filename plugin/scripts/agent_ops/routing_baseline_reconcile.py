"""Deterministic reconciliation of observed events and cumulative checkpoints."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterable, Sequence

    from agent_ops.routing_baseline_completions import Completion


def event_tokens(events: Iterable[tuple[str, int]]) -> int | None:
    """Sum distinct allocations, rejecting conflicting repeats."""
    seen: dict[str, int] = {}
    for event_id, tokens in events:
        if not event_id or tokens < 0:
            return None
        if seen.setdefault(event_id, tokens) != tokens:
            return None
    return sum(seen.values())


def cumulative_delta(counters: Sequence[int], start: int | None) -> int | None:
    """Return a proven bounded delta, rejecting resets and unknown boundaries."""
    if not counters or start is None or start < 0:
        return None
    prior = start
    for current in counters:
        if current < prior:
            return None
        prior = current
    return prior - start


def raw_facts(db: sqlite3.Connection, window: tuple[int, int]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, condition in (
        ("overall", "1"),
        ("orchestration", "role = 'orchestration'"),
        ("oversee", "role = 'orchestration' AND division = 'oversee'"),
    ):
        raw: object = db.execute(
            f"""SELECT count(*), coalesce(sum(input_tokens + output_tokens), 0),
                       count(*) FILTER (WHERE input_tokens IS NULL OR output_tokens IS NULL)
                FROM usage_facts WHERE occurred_at >= ? AND occurred_at < ?
                AND calls IS NOT NULL AND {condition}""",
            window,
        ).fetchone()
        match raw:
            case (int(count), int(tokens), int(unknown)):
                row = (count, tokens, unknown)
            case _:
                raise ValueError("Invalid SQLite aggregate result")
        result[name] = dict(
            zip(("rows", "known_tokens", "unknown_token_rows"), row, strict=True)
        )
    return result


def _session_reason(rows: list[Completion], host: str, session_id: str) -> str:
    if not rows:
        return "missing_completion"
    if any(
        row.host != host or (row.session_id and row.session_id != session_id)
        for row in rows
    ):
        return "conflicting_identity"
    if any(not row.run_id or (row.kind == "unit" and not row.unit_id) for row in rows):
        return "missing_binding_id"
    if len({(row.kind, row.run_id, row.unit_id) for row in rows}) != 1:
        return "ambiguous_binding"
    return _checkpoint_reason(rows)


def _checkpoint_reason(rows: Sequence[Completion]) -> str:
    ordered = sorted(rows, key=lambda row: row.timestamp)
    checkpoints: dict[float, int] = {}
    for row in ordered:
        if row.cumulative is None:
            return "unknown_cumulative_counters"
        if checkpoints.setdefault(row.timestamp, row.cumulative) != row.cumulative:
            return "conflicting_checkpoints"
    series = tuple(checkpoints.values())
    if cumulative_delta(series, series[0]) is None:
        return "reset_without_boundaries"
    return "matched_session_span_unknown"


def reconciliation(
    db: sqlite3.Connection,
    window: tuple[int, int],
    observations: dict[str, list[Completion]],
) -> dict[str, object]:
    groups: Counter[tuple[str, str, str]] = Counter()
    tokens: Counter[tuple[str, str, str]] = Counter()
    indexed_sessions: list[tuple[str, str, str, str, int, int]] = []
    alias_keys: defaultdict[tuple[str, str], set[str]] = defaultdict(set)
    rows = db.execute(
        """SELECT substr(event_id, 1, instr(event_id, ':') - 1) AS session_key,
                  host, role, session_id, count(*), coalesce(sum(input_tokens+output_tokens), 0)
           FROM usage_facts WHERE occurred_at >= ? AND occurred_at < ? AND calls IS NOT NULL
           GROUP BY session_key, host, role, session_id""",
        window,
    )
    raw: object
    for raw in rows:
        match raw:
            case (
                str(session_key),
                str(host),
                str(role),
                str(session_id),
                int(count),
                int(amount),
            ):
                pass
            case _:
                raise ValueError("Invalid SQLite session aggregate")
        indexed_sessions.append((session_key, host, role, session_id, count, amount))
        if session_key and session_id:
            alias_keys[host, session_id].add(session_key)
    observed_keys: set[str] = set()
    for session_key, host, role, session_id, count, amount in indexed_sessions:
        if session_key:
            observed_keys.add(session_key)
        if not session_key or not session_id:
            reason = "unassigned_event_key"
        elif len(alias_keys[host, session_id]) > 1:
            reason = "ambiguous_session_alias"
        else:
            reason = _session_reason(
                observations.get(session_key, []), host, session_id
            )
        key = (host, role, reason)
        groups[key] += count
        tokens[key] += amount
    duplicate_rows = sum(
        len(items) - len(set(items)) for items in observations.values()
    )
    return {
        "indexed": [
            {
                "harness": host,
                "role": role,
                "reason": reason,
                "rows": groups[host, role, reason],
                "known_tokens": tokens[host, role, reason],
            }
            for host, role, reason in sorted(groups)
        ],
        "exact_duplicate_completion_rows": duplicate_rows,
        "unmatched_completion_sessions": len(observations.keys() - observed_keys),
        "unapplied_cumulative_tokens": "unknown_window_boundaries",
        "historical_pricing": {
            "status": "unknown_request_level_components",
            "known_priced_tokens": 0,
            "unpriced_known_tokens": sum(tokens.values()),
            "scope": "text request counters, cache-write duration and applicable request context are unavailable",
        },
        "attempt_outcome_coverage": "unknown_unfrozen_bindings_and_outcomes",
    }
