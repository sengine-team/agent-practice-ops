"""Read cold transcripts and archive verified, offline JSONL files."""

from __future__ import annotations

import errno
import fcntl
import math
import os
import secrets
import signal
import stat
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.transcript_archive_codec import (
    archive_path,
    compress,
    digest_stream,
    file_identity,
    verify_digest,
    zstd_executable,
)
from agent_ops.transcript_archive_codec import (
    grok_activity_path as grok_activity_path,
)
from agent_ops.transcript_archive_codec import (
    has_source as has_source,
)
from agent_ops.transcript_archive_codec import (
    logical_path as logical_path,
)
from agent_ops.transcript_archive_codec import (
    read_archive as read_archive,
)
from agent_ops.transcript_archive_codec import (
    read_archive_edges as read_archive_edges,
)
from agent_ops.transcript_archive_codec import (
    read_text as read_text,
)
from agent_ops.transcript_archive_codec import (
    resolve_source as resolve_source,
)
from agent_ops.transcript_archive_codec import (
    source_stamp as source_stamp,
)

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path
    from typing import IO


@dataclass(frozen=True)
class ColdTranscript:
    """An operator-attested ended session in an allowlisted offline root."""

    path: Path
    root: Path
    ended_at: float
    cutoff: float

    def check(self, info: os.stat_result) -> None:
        """Require an owner-controlled, unlinked-to-others source older than cutoff."""
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & 0o022
        ):
            raise ValueError(
                "Source must be an owner-controlled regular file without links"
            )
        if not math.isfinite(self.ended_at) or not (
            0 < self.ended_at <= self.cutoff and info.st_mtime <= self.ended_at
        ):
            raise ValueError(
                "Source requires a cold session end time at or after its last write"
            )


def _check_directory(info: os.stat_result, *, in_root: bool) -> None:
    owner = os.getuid()
    writable = info.st_mode & 0o022
    if in_root:
        if info.st_uid != owner or writable:
            raise ValueError("Offline directories must be owner controlled")
    elif info.st_uid not in (0, owner) or (
        writable and not info.st_mode & stat.S_ISVTX
    ):
        raise ValueError("Source path crosses an uncontrolled directory")


@contextmanager
def _parent_fd(candidate: ColdTranscript) -> Generator[int]:
    root = candidate.root.absolute()
    path = candidate.path.absolute()
    if (
        not path.is_relative_to(root)
        or ".." in path.parts
        or ".." in root.parts
        or len(root.parts) == 1
        or path == root
        or path.suffix != ".jsonl"
    ):
        raise ValueError(
            "Source must be a .jsonl file inside the allowlisted offline root"
        )
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for depth, part in enumerate(path.parent.parts[1:], start=2):
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            _check_directory(os.fstat(fd), in_root=depth >= len(root.parts))
        yield fd
    finally:
        os.close(fd)


def preview(candidate: ColdTranscript) -> None:
    """Check cold evidence and the filesystem path without writing or taking a lease."""
    with _parent_fd(candidate) as parent:
        candidate.check(
            os.stat(candidate.path.name, dir_fd=parent, follow_symlinks=False)
        )


@contextmanager
def _writer_lease(source: IO[bytes]) -> Generator[None]:
    # Linux read leases refuse existing writers and block new writer opens.
    if sys.platform != "linux":
        raise OSError("Writer exclusion is unavailable on this host")
    previous = signal.signal(signal.SIGIO, signal.SIG_IGN)
    try:
        try:
            _ = fcntl.fcntl(source, fcntl.F_SETLEASE, fcntl.F_RDLCK)
        except OSError as exc:
            raise OSError("Cannot exclude transcript writers") from exc
        try:
            yield
        finally:
            _ = fcntl.fcntl(source, fcntl.F_SETLEASE, fcntl.F_UNLCK)
    finally:
        _ = signal.signal(signal.SIGIO, previous)


def _reuse(
    parent: int, name: str, source: IO[bytes], original: os.stat_result
) -> os.stat_result | None:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as archive:
        info = os.fstat(archive.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & 0o077
            or info.st_mtime_ns != original.st_mtime_ns
        ):
            raise ValueError(
                "Existing archive must be private and preserve the original mtime"
            )
        verify_digest(archive, digest_stream(source), original.st_size)
        os.fsync(archive.fileno())
    return info


def _publish(
    parent: int, name: str, source: IO[bytes], original: os.stat_result, executable: str
) -> os.stat_result:
    temp = f".transcript-{secrets.token_hex(16)}.tmp"
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temp, flags, 0o600, dir_fd=parent)
    with os.fdopen(fd, "w+b") as target:
        try:
            digest = compress(source, target, executable)
            _ = target.seek(0)
            verify_digest(target, digest, original.st_size)
            os.utime(target.fileno(), ns=(original.st_atime_ns, original.st_mtime_ns))
            os.fsync(target.fileno())
            os.link(
                temp, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False
            )
        finally:
            os.unlink(temp, dir_fd=parent)
        return os.fstat(target.fileno())


def archive(candidate: ColdTranscript) -> None:
    """Publish a verified sibling before removing the cold original."""
    executable = zstd_executable()
    with _parent_fd(candidate) as parent:
        source_name = candidate.path.name
        archive_name = archive_path(candidate.path).name
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(source_name, flags, dir_fd=parent)
        with os.fdopen(fd, "rb") as source:
            candidate.check(os.fstat(fd))
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise OSError("Another archive attempt has locked this source") from exc
            with _writer_lease(source):
                original = os.fstat(fd)
                candidate.check(original)
                published = _reuse(parent, archive_name, source, original)
                if published is None:
                    published = _publish(
                        parent, archive_name, source, original, executable
                    )
                os.fsync(parent)
                if (
                    fcntl.fcntl(fd, fcntl.F_GETLEASE) != fcntl.F_RDLCK
                    or file_identity(original) != file_identity(os.fstat(fd))
                    or file_identity(original)
                    != file_identity(
                        os.stat(source_name, dir_fd=parent, follow_symlinks=False)
                    )
                    or file_identity(published)
                    != file_identity(
                        os.stat(archive_name, dir_fd=parent, follow_symlinks=False)
                    )
                ):
                    raise OSError(
                        errno.EBUSY, "Transcript or archive changed during publication"
                    )
                os.unlink(source_name, dir_fd=parent)
                os.fsync(parent)
