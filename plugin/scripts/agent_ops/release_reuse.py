"""Share verified release archives between workers without extracting them again."""

from __future__ import annotations

import fcntl
import hashlib
import io
import subprocess
import tarfile
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path


@contextmanager
def building(store: Path, commit: str) -> Generator[None]:
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (store / f".build-{commit}.lock").open("ab") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def _archive_files(source: bytes) -> dict[str, str]:
    files: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(source), mode="r:") as archive:
        for entry in archive:
            if entry.isdir():
                continue
            if not entry.isreg() or entry.name in files:
                raise ValueError("invalid retained release entry")
            content = archive.extractfile(entry)
            if not isinstance(content, io.BufferedIOBase):
                raise ValueError("missing release entry")
            with content:
                value = hashlib.file_digest(content, "sha256").hexdigest()
            files[entry.name] = value + (":x" if entry.mode & 0o100 else ":-")
    return files


def verify(artifact: Path, source: bytes, manifest: dict[str, object]) -> None:
    """Compare the retained archive with a fresh Git export and its manifest."""
    if artifact.is_symlink() or artifact.parent.is_symlink() or not artifact.is_file():
        raise ValueError("unsafe retained release")
    with artifact.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != manifest.get("digest"):
            raise ValueError("retained release digest differs")
        _ = stream.seek(0)
        decoded = subprocess.run(
            ["zstd", "-qd", "-c"], stdin=stream, stdout=subprocess.PIPE, check=True
        ).stdout
    if decoded != source:
        raise ValueError("retained release conflicts with committed files")
    files = _archive_files(source)
    if files != manifest.get("files") or not files.get(
        "plugin/scripts/agent-ops", ""
    ).endswith(":x"):
        raise ValueError("retained release manifest differs")
