"""Telemetry files."""

from __future__ import annotations

import contextlib
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator


_FILESYSTEMS = {"tmpfs", "ext4", "xfs"}
LIMIT = 16 * 1024**2


def current_volume(root: Path, fd: int) -> None:
    fs = os.fstatvfs(fd)
    if fs.f_blocks * fs.f_frsize > 128 * 1024**2 or fs.f_bavail * fs.f_frsize < 4096:
        raise ValueError(
            "Need dedicated local telemetry storage capped at 128 MiB with free space"
        )
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        left, right = line.split(" - ", 1)
        if left.split()[4] == str(root) and right.split()[0] in _FILESYSTEMS:
            return
    raise ValueError("Need a dedicated telemetry mount")


@contextlib.contextmanager
def volume_file(folder: int, name: str, flags: int) -> Generator[int]:
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=folder)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or info.st_size > LIMIT
        ):
            raise ValueError("Unsafe telemetry file")
        yield fd
    finally:
        os.close(fd)
