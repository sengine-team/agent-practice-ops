"""Division plan blobs."""

from __future__ import annotations

import os
import subprocess
from tempfile import TemporaryFile
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path
    from typing import TextIO


MAX_BLOB_BATCH_BYTES = 1024 * 1024

_MAX_BLOB_BATCH_COUNT = 16


def git_env() -> dict[str, str]:
    return dict(
        os.environ,
        GIT_NO_LAZY_FETCH="1",
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
    )


def batch(repo: Path, args: Sequence[str], refs: Sequence[str]) -> bytes | None:
    """Run a bounded local Git batch with fetches and prompts disabled."""
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            input="".join(f"{ref}\n" for ref in refs).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=True,
            env=git_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout


def _bounded_batch(
    repo: Path,
    args: Sequence[str],
    refs: Sequence[str],
    maximum: int,
) -> bytes | None:
    """Read a pre-sized batch and reject output beyond its pinned bound."""
    output = batch(repo, args, refs)
    return output if output is not None and len(output) <= maximum else None


def _chunks(blobs: Sequence[tuple[str, int]]) -> tuple[tuple[str, ...], ...]:
    """Group known small blobs so no successful response exceeds the batch cap."""
    groups: list[tuple[str, ...]] = []
    current: list[str] = []
    current_size = 0
    for blob, size in blobs:
        if current and (
            len(current) >= _MAX_BLOB_BATCH_COUNT
            or current_size + size > MAX_BLOB_BATCH_BYTES
        ):
            groups.append(tuple(current))
            current = []
            current_size = 0
        current.append(blob)
        current_size += size
    if current:
        groups.append(tuple(current))
    return tuple(groups)


def _header_size(blob: str, line: str) -> int | None:
    fields = line.split()
    if len(fields) == 3 and fields[:2] == [blob, "blob"] and fields[2].isdigit():
        return int(fields[2])
    return None


def _blob_sizes(repo: Path, blobs: Sequence[str]) -> dict[str, int]:
    """Return only proven small blob sizes, in bounded metadata batches."""
    sizes: dict[str, int] = {}

    def read(chunk: Sequence[str]) -> None:
        if not chunk:
            return
        raw = _bounded_batch(
            repo,
            ["cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)"],
            chunk,
            len(chunk) * 128,
        )
        lines = (raw or b"").decode("ascii", "replace").splitlines()
        if len(lines) != len(chunk):
            if len(chunk) > 1:
                middle = len(chunk) // 2
                read(chunk[:middle])
                read(chunk[middle:])
            return
        for blob, line in zip(chunk, lines, strict=True):
            if (size := _header_size(blob, line)) is not None:
                sizes[blob] = size

    for start in range(0, len(blobs), _MAX_BLOB_BATCH_COUNT):
        read(blobs[start : start + _MAX_BLOB_BATCH_COUNT])
    return sizes


def _parse_texts(raw: bytes, requested: Sequence[str]) -> dict[str, tuple[str, str]]:
    texts: dict[str, tuple[str, str]] = {}
    cursor = 0
    for blob in requested:
        end = raw.find(b"\n", cursor)
        if end < 0:
            break
        size = _header_size(blob, raw[cursor:end].decode("ascii", "replace"))
        if size is None:
            break
        cursor = end + 1
        body_end = cursor + size
        if body_end >= len(raw) or raw[body_end : body_end + 1] != b"\n":
            break
        try:
            value = (
                raw[cursor:body_end].decode().replace("\r\n", "\n").replace("\r", "\n")
            )
        except UnicodeDecodeError:
            cursor = body_end + 1
            continue
        texts[blob] = (blob, value)
        cursor = body_end + 1
    return texts


def chunk_texts(
    repo: Path,
    requested: Sequence[str],
    sizes: Mapping[str, int],
) -> dict[str, tuple[str, str]]:
    """Read a bounded blob chunk, bisecting a failed group to retain healthy blobs."""
    if not requested:
        return {}
    maximum = sum(sizes[blob] for blob in requested) + len(requested) * 128
    raw = _bounded_batch(repo, ["cat-file", "--batch"], requested, maximum)
    texts = _parse_texts(raw or b"", requested)
    if len(texts) == len(requested) or len(requested) == 1:
        return texts
    middle = len(requested) // 2
    return chunk_texts(repo, requested[:middle], sizes) | chunk_texts(
        repo, requested[middle:], sizes
    )


def _stream_blob(
    repo: Path, first: str, plans: Sequence[str]
) -> Iterator[tuple[str, str, TextIO]]:
    try:
        with TemporaryFile(mode="w+t", encoding="utf-8") as stream:
            _ = subprocess.run(
                ["git", "-C", str(repo), "cat-file", "blob", first],
                stdout=stream,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                timeout=3,
                check=True,
                env=git_env(),
            )
            for plan in plans:
                _ = stream.seek(0)
                yield plan, first, stream
    except (OSError, subprocess.SubprocessError):
        return


def iter_blob_texts(
    repo: Path, plans: Mapping[str, str]
) -> Iterator[tuple[str, str, str | TextIO]]:
    """Consume each text or temporary stream before advancing the iterator."""
    names: dict[str, list[str]] = {}
    for plan, blob in plans.items():
        names.setdefault(blob, []).append(plan)
    sizes = _blob_sizes(repo, tuple(names))
    for requested in _chunks(tuple(sizes.items())):
        first = requested[0]
        if sizes[first] > MAX_BLOB_BATCH_BYTES:
            yield from _stream_blob(repo, first, names[first])
        else:
            for blob, (_, text) in chunk_texts(repo, requested, sizes).items():
                for plan in names[blob]:
                    yield plan, blob, text
