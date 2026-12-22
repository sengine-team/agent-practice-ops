"""Process, boot, mount and socket facts read without procfs."""

from __future__ import annotations

import ctypes
import errno
import os
import re
import resource
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_ops import host_os, worker_slot_identity

darwin_only = pytest.mark.skipif(not host_os.DARWIN, reason="reads macOS interfaces")


def test_boot_facts_are_stable() -> None:
    assert re.fullmatch(r"[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}", host_os.boot_id())
    assert host_os.boot_id() == host_os.boot_id()
    before = host_os.boottime_ns()
    assert 0 < before <= host_os.boottime_ns()


def test_peak_memory_is_reported_in_kib() -> None:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    # A Python process needs megabytes. Bytes read as KiB would look like gigabytes.
    assert 5_000 < host_os.peak_rss_kib(usage) < 8_000_000


def test_mount_rows_keep_spaces_and_refuse_unknown_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = "/dev/disk1s1 on / (apfs, local)\n//me@host/a on /Volumes/a b (smbfs)\n"
    monkeypatch.setattr(host_os, "_command", lambda *_: rows)
    assert host_os.mount_points() == [Path("/"), Path("/Volumes/a b")]
    monkeypatch.setattr(host_os, "_command", lambda *_: "map auto_home\n")
    with pytest.raises(ValueError, match="mount row"):
        _ = host_os.mount_points()


def test_socket_rows_keep_names_and_refuse_unknown_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    head = "Active LOCAL (UNIX) domain sockets\nAddress Type Recv-Q Send-Q Inode Conn Refs Nextref Addr\n"
    rows = "f2 stream 0 0 91 0 0 0 /tmp/b c.sock\nf3 dgram 0 0 0 1 0 0\n"
    monkeypatch.setattr(host_os, "_command", lambda *_: head + rows)
    assert host_os.unix_socket_names() == ["/tmp/b c.sock"]
    for broken in ("", head + "f2 stream\n"):
        monkeypatch.setattr(host_os, "_command", lambda *_, text=broken: text)
        with pytest.raises(ValueError, match="unreadable socket"):
            _ = host_os.unix_socket_names()


def test_failed_command_is_an_os_error() -> None:
    with pytest.raises(OSError, match="cannot run"):
        _ = host_os._command("/bin/sh", "-c", "exit 3")


@darwin_only
def test_live_process_child_and_exit() -> None:
    me = host_os.process_facts(os.getpid())
    assert me.parent == os.getppid()
    assert me.user > 0
    with subprocess.Popen(["/bin/sleep", "30"]) as child:
        try:
            facts = host_os.process_facts(child.pid)
            assert facts.parent == os.getpid()
            assert facts.start > me.start
            assert host_os.process_facts(child.pid).start == facts.start
            assert child.pid in host_os.child_pids(os.getpid(), 64)
            with pytest.raises(ValueError, match="child list"):
                _ = host_os.child_pids(os.getpid(), 0)
        finally:
            child.kill()
    with pytest.raises(ProcessLookupError):
        _ = host_os.process_facts(child.pid)


@darwin_only
def test_live_mounts_and_sockets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert Path("/") in host_os.mount_points()
    monkeypatch.chdir(tmp_path)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind("host-os live.sock")
        assert "host-os live.sock" in host_os.unix_socket_names()
    assert "host-os live.sock" not in host_os.unix_socket_names()


@pytest.mark.parametrize(("code", "fails"), [(0, False), (errno.EPERM, True)])
def test_empty_child_list_with_errno_is_a_failure(
    code: int, *, fails: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    def listchildpids(*_: object) -> int:
        if code:
            _ = ctypes.set_errno(code)
        return 0

    fake = SimpleNamespace(proc_listchildpids=listchildpids)
    monkeypatch.setattr(host_os, "_libproc", lambda: fake)
    _ = ctypes.set_errno(errno.EINVAL)  # A stale value must not count.
    if fails:
        with pytest.raises(OSError, match="Operation not permitted"):
            _ = host_os.child_pids(1, 4)
    else:
        assert host_os.child_pids(1, 4) == []


def test_unreadable_identity_on_macos_is_not_an_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable(_pid: int) -> str:
        raise FileNotFoundError("netstat")

    monkeypatch.setattr(host_os, "DARWIN", True)
    monkeypatch.setattr(host_os, "boot_id", lambda: "boot")
    monkeypatch.setattr(worker_slot_identity, "process_identity", unreadable)
    with pytest.raises(FileNotFoundError):
        _ = worker_slot_identity.exited("boot/999999999/1")
