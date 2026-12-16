"""Build usage groups and coverage from a consistent SQLite read transaction."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.dashboard_index_metrics import Aggregate, combine, metrics, sort_key
from agent_ops.dashboard_index_types import (
    ContextSession,
    DashboardIndexError,
    MetricCoverage,
    UsageResult,
    UsageRow,
)

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Mapping

    from agent_ops.dashboard_index_types import (
        RateBook,
        UsageGroup,
        UsageQuery,
        UsageWindow,
    )

_WINDOW_SECONDS: Mapping[UsageWindow, float] = {
    "6h": 6 * 60 * 60,
    "24h": 24 * 60 * 60,
    "7d": 7 * 24 * 60 * 60,
}
_GROUP_COLUMNS: Mapping[UsageGroup, tuple[str, ...]] = {
    "role": ("role",),
    "model": ("host", "model"),
    "role_model": ("role", "host", "model"),
    "plugin": ("plugin", "skill"),
    "skill": ("skill",),
    "tool": ("tool",),
    "context": (),
}


def _count(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _aggregates(
    connection: sqlite3.Connection,
    group: UsageGroup,
    where: str,
    parameters: tuple[object, ...],
) -> tuple[Aggregate, ...]:
    if group == "context":
        return _context_aggregates(connection, where, parameters)
    columns = _GROUP_COLUMNS[group]
    quoted = ", ".join(columns)
    required_columns = ("plugin",) if group == "plugin" else columns
    required = " AND ".join(f"{column} IS NOT NULL" for column in required_columns)
    condition = f"{where} AND {required}"
    raw_rows = connection.execute(
        f"""
        SELECT {quoted}, model, SUM(calls), SUM(turns),
               SUM(input_tokens), SUM(output_tokens),
               SUM(cached_input_tokens), COUNT(*)
        FROM usage_facts WHERE {condition} GROUP BY {quoted}, model
        """,
        parameters,
    ).fetchall()
    grouped: dict[tuple[str | None, ...], list[Aggregate]] = {}
    for raw in raw_rows:
        key = tuple(raw[position] for position in range(len(columns)))
        grouped.setdefault(key, []).append(
            Aggregate(
                key=key,
                model=str(raw[len(columns)]),
                calls=_count(raw[len(columns) + 1]),
                turns=_count(raw[len(columns) + 2]),
                input_tokens=_count(raw[len(columns) + 3]),
                output_tokens=_count(raw[len(columns) + 4]),
                cached_input_tokens=_count(raw[len(columns) + 5]),
                invocations=int(raw[len(columns) + 6]),
            )
        )
    combined = tuple(combine(key, values) for key, values in grouped.items())
    return tuple(sorted(combined, key=lambda item: sort_key(group, item)))


def _context_aggregates(
    connection: sqlite3.Connection, where: str, parameters: tuple[object, ...]
) -> tuple[Aggregate, ...]:
    values = [
        int(row[0])
        for row in connection.execute(
            f"SELECT context_tokens FROM usage_facts WHERE {where} AND context_tokens IS NOT NULL",
            parameters,
        ).fetchall()
    ]
    if not values:
        return ()
    ordered = sorted(values)
    return (
        Aggregate(
            key=(),
            model="",
            calls=None,
            turns=len(values),
            input_tokens=None,
            output_tokens=None,
            cached_input_tokens=None,
            invocations=len(values),
            peak=ordered[-1],
            p50=ordered[(len(ordered) - 1) // 2],
            p90=ordered[(9 * len(ordered) + 9) // 10 - 1],
        ),
    )


def _coverage(
    connection: sqlite3.Connection, where: str, parameters: tuple[object, ...]
) -> Mapping[str, Mapping[str, MetricCoverage]]:
    rows = connection.execute(
        f"""
        SELECT host, COUNT(*), SUM(input_tokens IS NOT NULL),
               SUM(output_tokens IS NOT NULL), SUM(cached_input_tokens IS NOT NULL),
               SUM(calls IS NOT NULL), SUM(turns IS NOT NULL),
               SUM(context_tokens IS NOT NULL)
        FROM usage_facts WHERE {where} GROUP BY host
        """,
        parameters,
    ).fetchall()
    names = (
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
        "calls",
        "turns",
        "context_tokens",
    )
    return {
        str(row[0]): {
            name: MetricCoverage(observed=int(row[position + 2]), eligible=int(row[1]))
            for position, name in enumerate(names)
        }
        for row in rows
    }


def _top_sessions(
    connection: sqlite3.Connection, where: str, parameters: tuple[object, ...]
) -> tuple[ContextSession, ...]:
    rows = connection.execute(
        f"""
        SELECT session_id, host, model, context_tokens FROM (
            SELECT session_id, host, model, context_tokens, ROW_NUMBER() OVER (
                PARTITION BY session_id, host ORDER BY context_tokens DESC, model
            ) AS rank FROM usage_facts
            WHERE {where} AND context_tokens >= 100000 AND session_id != ''
        ) WHERE rank = 1 ORDER BY context_tokens DESC, session_id, host, model LIMIT 10
        """,
        parameters,
    ).fetchall()
    return tuple(
        ContextSession(
            session_id=str(row[0]),
            host=str(row[1]),
            model=str(row[2]),
            peak_input_tokens=int(row[3]),
        )
        for row in rows
    )


def _where(
    query: UsageQuery, start: float, stop: float
) -> tuple[str, tuple[object, ...]]:
    conditions = ["occurred_at >= ?", "occurred_at < ?"]
    values: list[object] = [start, stop]
    for name, value in (
        ("division", query.division),
        ("repo", query.repo),
        ("role", query.role),
        ("model", query.model),
    ):
        if value is not None:
            conditions.append(f"{name} = ?")
            values.append(value)
    return " AND ".join(conditions), tuple(values)


def query_usage(
    reader: sqlite3.Connection, rates: RateBook, query: UsageQuery, moment: float
) -> UsageResult:
    """Project indexed data only; a warm request never opens a source file."""
    if not 1 <= query.limit <= 100:
        raise DashboardIndexError("limit must be between 1 and 100")
    start = moment - _WINDOW_SECONDS[query.window]
    where, parameters = _where(query, start, moment)
    aggregates = _aggregates(reader, query.group, where, parameters)
    rows = tuple(
        UsageRow(key=item.key, metrics=metrics(rates, (item,)))
        for item in aggregates[: query.limit]
    )
    return UsageResult(
        window_start=start,
        as_of=moment,
        rows=rows,
        total=len(aggregates),
        totals=metrics(rates, aggregates),
        coverage=_coverage(reader, where, parameters),
        rate_version=rates.version,
        top_sessions=_top_sessions(reader, where, parameters)
        if query.group == "context"
        else (),
    )
