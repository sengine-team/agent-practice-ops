"""Incremental SQLite usage index for Phase 1 normalized activity."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from threading import RLock
from typing import TYPE_CHECKING, Literal, final

from agent_ops.dashboard_index_live import UsageCollector as UsageCollector
from agent_ops.dashboard_index_query import query_usage
from agent_ops.dashboard_index_rates import load_rates as load_rates
from agent_ops.dashboard_index_source import (
    checkpoint_digest,
    initial_checkpoint,
    read_batch,
    source_replaced,
)
from agent_ops.dashboard_index_stamps import FactCheckpoint, RefreshSource
from agent_ops.dashboard_index_types import (
    ContextSession as ContextSession,
)
from agent_ops.dashboard_index_types import (
    DashboardIndexError,
    IngestResult,
    RateBook,
    SourceCheckpoint,
    SourceSpec,
    UsageFact,
    UsageQuery,
    UsageResult,
)
from agent_ops.dashboard_index_types import (
    DecodedLine as DecodedLine,
)
from agent_ops.dashboard_index_types import (
    MetricCoverage as MetricCoverage,
)
from agent_ops.dashboard_index_types import (
    ModelRate as ModelRate,
)
from agent_ops.dashboard_index_types import (
    UsageGroup as UsageGroup,
)
from agent_ops.dashboard_index_types import (
    UsageMetrics as UsageMetrics,
)
from agent_ops.dashboard_index_types import (
    UsageRow as UsageRow,
)
from agent_ops.dashboard_index_types import (
    UsageWindow as UsageWindow,
)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path
    from types import TracebackType


WAL_SIZE_LIMIT_BYTES = 16 * 1024 * 1024
CHECKPOINT_INTERVAL_SECONDS = 300.0


@final
class DashboardIndex:
    """The sole writer of derived dashboard facts, keys, and checkpoints."""

    def __init__(self, path: Path, *, rate_book: RateBook | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._reader_uri = path.resolve().as_uri() + "?mode=ro"
        self._connection = sqlite3.connect(path, check_same_thread=False)
        self._write_lock = RLock()
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=NORMAL")
        self._connection.execute(f"PRAGMA journal_size_limit={WAL_SIZE_LIMIT_BYTES}")
        self._closed = False
        self._last_checkpoint = time.monotonic()
        self._rates = rate_book or RateBook()
        self._create_schema()

    def checkpoint(
        self, mode: Literal["PASSIVE", "TRUNCATE"] = "PASSIVE"
    ) -> tuple[int, int, int]:
        """Flush WAL frames into the main database file."""
        if mode not in ("PASSIVE", "TRUNCATE"):
            raise ValueError(f"unsupported checkpoint mode: {mode!r}")
        with self._write_lock:
            row = self._connection.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
            self._last_checkpoint = time.monotonic()
        if row is None:
            return (0, 0, 0)
        return (int(row[0]), int(row[1]), int(row[2]))

    def _maybe_checkpoint(self, *, idle: bool = False) -> None:
        if time.monotonic() - self._last_checkpoint >= CHECKPOINT_INTERVAL_SECONDS:
            _ = self.checkpoint("TRUNCATE" if idle else "PASSIVE")

    def close(self) -> None:
        """Checkpoint and close the local database connection."""
        with self._write_lock:
            if self._closed:
                return
            self._closed = True
            try:
                _ = self._connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                self._connection.close()

    def __enter__(self) -> DashboardIndex:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self.close()

    def ingest(
        self,
        spec: SourceSpec,
        *,
        observed_at: float | None = None,
        max_complete_lines: int = 2048,
    ) -> IngestResult:
        """Commit a bounded batch of complete lines, facts, offsets, and decoder state."""
        if max_complete_lines < 1:
            raise DashboardIndexError("max_complete_lines must be at least one")
        now = time.time() if observed_at is None else observed_at
        with self._write_lock, self._connection, spec.path.open("rb") as source:
            prior = self.source_status(spec.source_id)
            stat = os.fstat(source.fileno())
            replaced = source_replaced(source, stat, prior)
            cursor = (
                initial_checkpoint(spec, stat, now)
                if replaced or prior is None
                else prior
            )
            _ = self._connection.execute("BEGIN IMMEDIATE")
            if replaced:
                self._delete_source(spec.source_id)
            batch = read_batch(
                source, spec, cursor, max_complete_lines, self._store_fact
            )
            self._store_checkpoint(
                replace(
                    cursor,
                    path=os.fspath(spec.path),
                    offset=batch.offset,
                    line_number=batch.line_number,
                    head_digest=checkpoint_digest(source, batch.offset),
                    decoder_state=batch.state,
                    observed_at=now,
                )
            )
        self._maybe_checkpoint()
        return IngestResult(
            source_id=spec.source_id,
            offset=batch.offset,
            line_number=batch.line_number,
            inserted=batch.inserted,
            duplicate=batch.duplicate,
            replaced=replaced,
            complete=batch.complete,
            observed_at=now,
        )

    def replace_source(
        self,
        source_id: str,
        facts: Iterable[UsageFact],
        *,
        observed_at: float | None = None,
    ) -> IngestResult:
        """Replace a non-append source using already normalized facts in one transaction."""
        moment = time.time() if observed_at is None else observed_at
        with self._write_lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            inserted, duplicate = self._replace_source(source_id, facts, moment)
        self._maybe_checkpoint()
        return IngestResult(
            source_id=source_id,
            offset=0,
            line_number=0,
            inserted=inserted,
            duplicate=duplicate,
            replaced=True,
            complete=True,
            observed_at=moment,
        )

    def source_ids(self) -> set[str]:
        with closing(self._reader()) as reader:
            return {
                str(row[0])
                for row in reader.execute("SELECT source_id FROM source_checkpoints")
            }

    def refresh_sources(
        self,
        changed: Iterable[RefreshSource],
        removed: Iterable[str],
        *,
        observed_at: float,
    ) -> None:
        """Publish one refresh, including source removals, in a single commit."""
        changed_items = tuple(changed)
        removed_items = tuple(removed)
        if not changed_items and not removed_items:
            self._maybe_checkpoint(idle=True)
            return
        with self._write_lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            for source in changed_items:
                _ = self._replace_source(source.source_id, source.facts, observed_at)
                self._store_fact_checkpoint(source)
            for source_id in removed_items:
                self._delete_source(source_id)
        self._maybe_checkpoint()

    def fact_checkpoints(self, lookup_keys: Iterable[str]) -> dict[str, FactCheckpoint]:
        """Return durable pre-parse checkpoints in bounded SQLite reads."""
        keys = tuple(dict.fromkeys(lookup_keys))
        checkpoints: dict[str, FactCheckpoint] = {}
        with closing(self._reader()) as reader:
            for offset in range(0, len(keys), 900):
                batch = keys[offset : offset + 900]
                if not batch:
                    continue
                marks = ", ".join("?" for _ in batch)
                rows = reader.execute(
                    "SELECT lookup_key, source_id, stamp FROM fact_checkpoints "
                    f"WHERE lookup_key IN ({marks})",
                    batch,
                )
                for lookup_key, source_id, stamp in rows:
                    checkpoints[str(lookup_key)] = FactCheckpoint(
                        str(source_id), str(stamp)
                    )
        return checkpoints

    def _replace_source(
        self, source_id: str, facts: Iterable[UsageFact], moment: float
    ) -> tuple[int, int]:
        self._delete_source(source_id)
        inserted = duplicate = 0
        for fact in facts:
            if self._store_fact(source_id, fact):
                inserted += 1
            else:
                duplicate += 1
        self._connection.execute(
            """
            INSERT INTO source_checkpoints
                (source_id, path, device, inode, offset, line_number, head_digest,
                 decoder_state, observed_at)
            VALUES (?, '', 0, 0, 0, 0, '', '', ?)
            """,
            (source_id, moment),
        )
        return inserted, duplicate

    def source_status(self, source_id: str) -> SourceCheckpoint | None:
        """Read one checkpoint without opening or parsing the corresponding source."""
        with closing(self._reader()) as reader:
            row = reader.execute(
                """
                SELECT path, device, inode, offset, line_number, head_digest, decoder_state,
                       observed_at
                FROM source_checkpoints WHERE source_id = ?
                """,
                (source_id,),
            ).fetchone()
        if row is None:
            return None
        return SourceCheckpoint(
            source_id=source_id,
            path=str(row[0]),
            device=int(row[1]),
            inode=int(row[2]),
            offset=int(row[3]),
            line_number=int(row[4]),
            head_digest=str(row[5]),
            decoder_state=str(row[6]),
            observed_at=float(row[7]),
        )

    def query_usage(
        self, query: UsageQuery, *, as_of: float | None = None
    ) -> UsageResult:
        """Project a single committed view without opening any source file."""
        moment = time.time() if as_of is None else as_of
        with closing(self._reader()) as reader:
            _ = reader.execute("BEGIN")
            return query_usage(reader, self._rates, query, moment)

    def _reader(self) -> sqlite3.Connection:
        return sqlite3.connect(self._reader_uri, uri=True)

    def _create_schema(self) -> None:
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS source_checkpoints (
                source_id TEXT PRIMARY KEY, path TEXT NOT NULL, device INTEGER NOT NULL,
                inode INTEGER NOT NULL, offset INTEGER NOT NULL, line_number INTEGER NOT NULL,
                head_digest TEXT NOT NULL, decoder_state TEXT NOT NULL, observed_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS source_event_keys (
                source_id TEXT NOT NULL, event_id TEXT NOT NULL,
                PRIMARY KEY (source_id, event_id)
            );
            CREATE TABLE IF NOT EXISTS fact_checkpoints (
                lookup_key TEXT PRIMARY KEY, source_id TEXT NOT NULL, stamp TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS usage_facts (
                event_id TEXT PRIMARY KEY CHECK (event_id != ''), occurred_at REAL NOT NULL,
                host TEXT NOT NULL, division TEXT NOT NULL, repo TEXT NOT NULL,
                role TEXT NOT NULL, model TEXT NOT NULL, session_id TEXT NOT NULL,
                input_tokens INTEGER, output_tokens INTEGER, cached_input_tokens INTEGER,
                calls INTEGER, turns INTEGER, plugin TEXT, skill TEXT, tool TEXT,
                context_tokens INTEGER
            );
            CREATE INDEX IF NOT EXISTS source_event_lookup ON source_event_keys (event_id);
            CREATE INDEX IF NOT EXISTS usage_facts_timestamp ON usage_facts (occurred_at);
            CREATE INDEX IF NOT EXISTS usage_facts_filter
                ON usage_facts (division, repo, role, model, occurred_at);
            """
        )

    def _store_checkpoint(self, checkpoint: SourceCheckpoint) -> None:
        self._connection.execute(
            """
            INSERT INTO source_checkpoints
                (source_id, path, device, inode, offset, line_number, head_digest,
                 decoder_state, observed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET
                path=excluded.path, device=excluded.device, inode=excluded.inode,
                offset=excluded.offset, line_number=excluded.line_number,
                head_digest=excluded.head_digest, decoder_state=excluded.decoder_state,
                observed_at=excluded.observed_at
            """,
            (
                checkpoint.source_id,
                checkpoint.path,
                checkpoint.device,
                checkpoint.inode,
                checkpoint.offset,
                checkpoint.line_number,
                checkpoint.head_digest,
                checkpoint.decoder_state,
                checkpoint.observed_at,
            ),
        )

    def _store_fact_checkpoint(self, source: RefreshSource) -> None:
        self._connection.execute(
            """
            INSERT INTO fact_checkpoints (lookup_key, source_id, stamp) VALUES (?, ?, ?)
            ON CONFLICT(lookup_key) DO UPDATE SET
                source_id=excluded.source_id, stamp=excluded.stamp
            """,
            (source.lookup_key, source.source_id, source.stamp),
        )

    def _delete_source(self, source_id: str) -> None:
        _ = self._connection.execute(
            """
            DELETE FROM usage_facts
            WHERE event_id IN (SELECT event_id FROM source_event_keys WHERE source_id = ?)
              AND NOT EXISTS (
                  SELECT 1 FROM source_event_keys
                  WHERE event_id = usage_facts.event_id AND source_id != ?
              )
            """,
            (source_id, source_id),
        )
        _ = self._connection.execute(
            "DELETE FROM source_event_keys WHERE source_id = ?", (source_id,)
        )
        _ = self._connection.execute(
            "DELETE FROM fact_checkpoints WHERE source_id = ?", (source_id,)
        )
        _ = self._connection.execute(
            "DELETE FROM source_checkpoints WHERE source_id = ?", (source_id,)
        )

    def _store_fact(self, source_id: str, fact: UsageFact) -> bool:
        _ = self._connection.execute(
            "INSERT INTO source_event_keys VALUES (?, ?) ON CONFLICT DO NOTHING",
            (source_id, fact.event_id),
        )
        inserted = self._connection.execute(
            """
            INSERT INTO usage_facts VALUES
                (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_id) DO NOTHING
            """,
            (
                fact.event_id,
                fact.occurred_at,
                fact.host,
                fact.division,
                fact.repo,
                fact.role,
                fact.model,
                fact.session_id,
                fact.input_tokens,
                fact.output_tokens,
                fact.cached_input_tokens,
                fact.calls,
                fact.turns,
                fact.plugin,
                fact.skill,
                fact.tool,
                fact.context_tokens,
            ),
        )
        return inserted.rowcount == 1
