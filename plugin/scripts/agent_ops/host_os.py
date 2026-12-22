"""Read process, boot, mount and socket facts on macOS, which has no ``/proc``."""

from __future__ import annotations

import ctypes
import os
import re
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    import resource

DARWIN = sys.platform == "darwin"
# struct proc_bsdinfo and struct proc_taskinfo from <sys/proc_info.h>.
_BSDINFO, _BSD_FORMAT = 3, "@12I16s32s5Ii2Q"
_TASKINFO, _TASK_FORMAT = 4, "@6Q12i"
_MOUNT = re.compile(r"^.+? on (/.*) \([^()]*\)$")


class ProcessFacts(NamedTuple):
    """A process's start time in microseconds, its parent and its CPU counters."""

    start: int
    parent: int
    user: int
    system: int


def lacks_proc(root: Path) -> bool:
    """Say whether macOS must answer because ``root``, normally /proc, is absent."""
    return DARWIN and not root.is_dir()


def _command(*argv: str) -> str:
    """Return a system command's output; failure is an OSError, like a /proc read."""
    try:
        return subprocess.run(
            argv,
            check=True,
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=10,
        ).stdout
    except subprocess.SubprocessError as exc:
        raise OSError(f"cannot run {argv[0]}") from exc


def _libproc() -> ctypes.CDLL:
    return ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)


def _pidinfo(pid: int, flavor: int, layout: str) -> tuple[int, ...]:
    buffer = ctypes.create_string_buffer(struct.calcsize(layout))
    ctypes.set_errno(0)
    size = _libproc().proc_pidinfo(
        ctypes.c_int(pid),
        ctypes.c_int(flavor),
        ctypes.c_uint64(0),
        buffer,
        ctypes.c_int(len(buffer)),
    )
    if size != len(buffer):
        # OSError maps ESRCH to ProcessLookupError and EPERM to PermissionError.
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(pid))
    return struct.unpack(layout, buffer.raw)


def boot_id() -> str:
    """Return the identifier that changes at every boot."""
    if DARWIN:
        value = ctypes.create_string_buffer(64)
        size = ctypes.c_size_t(len(value))
        name = b"kern.bootsessionuuid"
        if _libproc().sysctlbyname(name, value, ctypes.byref(size), None, 0) != 0:
            raise OSError("cannot read the boot session")
        return value.value.decode("ascii").lower()
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()


def boottime_ns() -> int:
    """Return nanoseconds since boot, counting time asleep."""
    # macOS has no CLOCK_BOOTTIME; its CLOCK_MONOTONIC already counts sleep.
    clock = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
    return time.clock_gettime_ns(clock)


def peak_rss_kib(usage: resource.struct_rusage) -> int:
    """Return peak memory in KiB. macOS reports it in bytes."""
    return usage.ru_maxrss // 1024 if DARWIN else usage.ru_maxrss


def process_facts(pid: int) -> ProcessFacts:
    """Read one macOS process, or raise ProcessLookupError when it is gone."""
    bsd = _pidinfo(pid, _BSDINFO, _BSD_FORMAT)
    task = _pidinfo(pid, _TASKINFO, _TASK_FORMAT)
    return ProcessFacts(bsd[-2] * 1_000_000 + bsd[-1], bsd[4], task[2], task[3])


def child_pids(pid: int, limit: int) -> list[int]:
    """List a macOS process's direct children, refusing more than ``limit``."""
    buffer = (ctypes.c_int * (limit + 1))()
    count = _libproc().proc_listchildpids(
        ctypes.c_int(pid), buffer, ctypes.c_int(ctypes.sizeof(buffer))
    )
    if not 0 <= count <= limit:
        raise ValueError("unreadable or oversize child list")
    return list(buffer[:count])


def thread_count() -> int:
    """Count the threads that make a fork unsafe."""
    if DARWIN:
        # The kernel parks idle libdispatch workers here, and they hold no locks.
        # A total would count them, so count the threads that run Python.
        return threading.active_count()
    return sum(1 for _ in Path("/proc/self/task").iterdir())


def mount_points() -> list[Path]:
    """List macOS mount points, refusing output this parser does not know."""
    points: list[Path] = []
    for row in _command("/sbin/mount").splitlines():
        match = _MOUNT.fullmatch(row)
        if match is None:
            raise ValueError("unreadable mount row")
        points.append(Path(match[1]))
    return points


def unix_socket_names() -> list[str]:
    """List the names macOS Unix sockets were bound with, absolute or relative."""
    rows = _command("/usr/sbin/netstat", "-n", "-a", "-f", "unix").splitlines()
    if len(rows) < 2 or rows[1].split()[:2] != ["Address", "Type"]:
        raise ValueError("unreadable socket table")
    fields = [row.split(maxsplit=8) for row in rows[2:]]
    if any(len(row) < 8 for row in fields):
        raise ValueError("unreadable socket row")
    return [row[8] for row in fields if len(row) == 9]
