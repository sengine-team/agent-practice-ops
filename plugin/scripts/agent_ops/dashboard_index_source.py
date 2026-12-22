"""Recognize source replacement and advance complete-line checkpoints."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.dashboard_index_types import SourceCheckpoint

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import BinaryIO

    from agent_ops.dashboard_index_types import SourceSpec, UsageFact


@dataclass(frozen=True)
class Batch:
    offset: int
    line_number: int
    state: str
    inserted: int
    duplicate: int
    complete: bool


def initial_checkpoint(
    spec: SourceSpec, stat: os.stat_result, now: float
) -> SourceCheckpoint:
    return SourceCheckpoint(
        source_id=spec.source_id,
        path=os.fspath(spec.path),
        device=stat.st_dev,
        inode=stat.st_ino,
        offset=0,
        line_number=0,
        decoder_state=spec.initial_state,
        head_digest="",
        observed_at=now,
    )


def checkpoint_digest(source: BinaryIO, offset: int) -> str:
    source.seek(0)
    digest = hashlib.sha256(source.read(min(offset, 4096)))
    if offset > 4096:
        source.seek(max(4096, offset - 4096))
        digest.update(source.read(min(offset - 4096, 4096)))
    return digest.hexdigest()


def source_replaced(
    source: BinaryIO, stat: os.stat_result, prior: SourceCheckpoint | None
) -> bool:
    return prior is not None and (
        prior.device != stat.st_dev
        or prior.inode != stat.st_ino
        or stat.st_size < prior.offset
        or prior.head_digest != checkpoint_digest(source, prior.offset)
    )


def read_batch(
    source: BinaryIO,
    spec: SourceSpec,
    checkpoint: SourceCheckpoint,
    limit: int,
    store: Callable[[str, UsageFact], bool],
) -> Batch:
    offset, line_number, state = (
        checkpoint.offset,
        checkpoint.line_number,
        checkpoint.decoder_state,
    )
    source.seek(offset)
    inserted = duplicate = 0
    for _ in range(limit):
        line = source.readline()
        if not line.endswith(b"\n"):
            break
        line_number += 1
        decoded = spec.decoder(line.decode("utf-8"), spec.source_id, line_number, state)
        state = decoded.state
        for fact in decoded.facts:
            if store(spec.source_id, fact):
                inserted += 1
            else:
                duplicate += 1
        offset = source.tell()
    return Batch(
        offset,
        line_number,
        state,
        inserted,
        duplicate,
        offset == os.fstat(source.fileno()).st_size,
    )
