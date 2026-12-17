"""Physical transcript paths and streaming zstd operations."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path
    from typing import IO

_CHUNK = 1024 * 1024


def logical_path(path: Path) -> Path:
    """Map a compressed sibling to the original logical name."""
    return path.with_suffix("") if path.name.endswith(".jsonl.zst") else path


def archive_path(path: Path) -> Path:
    return path.with_suffix(".jsonl.zst")


def _find_source(live: Path) -> Path | None:
    if live.is_file():
        return live
    if live.suffix == ".jsonl":
        archive = archive_path(live)
        try:
            _ = archive.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        return archive
    return None


def resolve_source(path: Path) -> Path:
    """Find the physical source, preferring the live file during publication."""
    live = logical_path(path)
    return (_find_source(live) or live) if live.suffix == ".jsonl" else live


def has_source(path: Path) -> bool:
    """Check for a live file or an archive, including one that must fail validation."""
    return _find_source(logical_path(path)) is not None


def grok_activity_path(path: Path) -> Path:
    """Find the activity stream next to a Grok usage or events file."""
    path = logical_path(path)
    if path.name not in ("usage.json", "events.jsonl"):
        return path
    candidates = [path.with_name("updates.jsonl")]
    agent_host = next((p for p in path.parents if p.name == "agent-host"), None)
    if agent_host is not None:
        sid = path.parent.name
        relative = f"agent-transcripts/{sid}/{sid}.jsonl"
        candidates.extend(
            project / relative for project in sorted(agent_host.glob("projects/*"))
        )
        candidates.extend(root / relative for root in (agent_host.parent, agent_host))
    return next((candidate for candidate in candidates if has_source(candidate)), path)


def read_archive_edges(
    path: Path, *, head_size: int, tail_size: int
) -> tuple[bytes, bytes, int]:
    """Stream archive edges with bounded memory and return the uncompressed size."""
    with read_archive(path) as contents:
        head = contents.read(head_size)
        count = len(head)
        tail = b""
        while chunk := contents.read(_CHUNK):
            count += len(chunk)
            tail = (tail + chunk)[-tail_size:]
    return head, tail, count


def zstd_executable() -> str:
    executable = shutil.which("zstd")
    if executable is None:
        raise FileNotFoundError("zstd is required for transcript archives")
    return executable


def _decode(source: IO[bytes]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [zstd_executable(), "-q", "-d", "-c"],
        stdin=source,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )


@contextmanager
def _decoded(source: IO[bytes]) -> Generator[IO[bytes]]:
    with _decode(source) as decoder:
        output = decoder.stdout
        assert output is not None
        try:
            yield output
        finally:
            output.close()
            if decoder.wait() != 0:
                raise OSError("zstd could not decompress the transcript archive")


def _open_archive(path: Path) -> IO[bytes]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"Archive is not a regular file: {path}")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def read_archive(path: Path) -> Generator[IO[bytes]]:
    """Read a physical archive to EOF and check the decoder's exit status."""
    try:
        with _open_archive(path) as source, _decoded(source) as contents:
            yield contents
    except OSError as exc:
        # A missing decoder or a vanished archive is a failed refresh, not missing data.
        raise OSError(f"Cannot read transcript archive {path}: {exc}") from exc


def read_text(path: Path) -> str | None:
    """Read a logical transcript, returning None for an inaccessible live file."""
    live = logical_path(path)
    try:
        return live.read_text(encoding="utf-8", errors="replace")
    except OSError:
        source = resolve_source(live)
        if source == live:
            return None
    with read_archive(source) as contents:
        return contents.read().decode("utf-8", errors="replace")


def source_stamp(path: Path) -> tuple[int, ...]:
    """Stamp the resolved file, including an archive's identity and change time."""
    try:
        return file_identity(resolve_source(path).stat())
    except FileNotFoundError:
        return ()


def file_identity(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_uid,
        info.st_mode,
        info.st_nlink,
    )


def digest_stream(
    source: IO[bytes], copy_to: IO[bytes] | None = None
) -> tuple[bytes, int]:
    digest = hashlib.sha256()
    count = 0
    while chunk := source.read(_CHUNK):
        digest.update(chunk)
        count += len(chunk)
        if copy_to is not None:
            _ = copy_to.write(chunk)
    return digest.digest(), count


def compress(
    source: IO[bytes], target: IO[bytes], executable: str
) -> tuple[bytes, int]:
    with subprocess.Popen(
        [executable, "-q", "-c"],
        stdin=subprocess.PIPE,
        stdout=target,
        stderr=subprocess.DEVNULL,
    ) as encoder:
        pipe = encoder.stdin
        assert pipe is not None
        with pipe:
            digest = digest_stream(source, pipe)
        if encoder.wait() != 0:
            raise OSError("zstd could not compress the transcript")
    return digest


def verify_digest(archive: IO[bytes], expected: tuple[bytes, int], size: int) -> None:
    with _decoded(archive) as content:
        actual = digest_stream(content)
    if actual != expected or actual[1] != size:
        raise ValueError("Archive SHA-256 or byte count differs from original")
