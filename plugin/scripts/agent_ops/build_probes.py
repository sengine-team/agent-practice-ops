"""Build probes."""

from __future__ import annotations

import os
import stat
import time
from dataclasses import dataclass
from itertools import repeat
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import host_os
from agent_ops.build_progress import (
    CpuTicks,
    FileMetadata,
    ProcessIdentity,
)
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Generator


PROC = Path("/proc")


@dataclass
class Budget:
    deadline: float
    reads: int = 1024
    processes: int = 512
    probes: int = 128
    entries: int = 64

    def check(self) -> None:
        if time.monotonic() >= self.deadline:
            raise TimeoutError("sample budget exhausted")

    def charge_read(self) -> None:
        self.reads -= 1
        self.check()
        if self.reads < 0:
            raise ValueError("process read budget exhausted")

    def read(self, path: Path) -> str:
        self.charge_read()
        with path.open("rb") as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError("oversize proc record")
        return raw.decode(errors="replace")


def process_stat(pid: int, budget: Budget) -> tuple[ProcessIdentity, int, CpuTicks]:
    if host_os.lacks_proc(PROC):
        budget.charge_read()
        facts = host_os.process_facts(pid)
        return (
            ProcessIdentity(pid, facts.start),
            facts.parent,
            CpuTicks(facts.user, facts.system),
        )
    fields = budget.read(PROC / str(pid) / "stat").rsplit(")", 1)[-1].split()
    return (
        ProcessIdentity(pid, int(fields[19])),
        int(fields[1]),
        CpuTicks(int(fields[11]), int(fields[12])),
    )


def _children(pid: int, budget: Budget) -> Generator[tuple[int, int]]:
    if host_os.lacks_proc(PROC):
        budget.charge_read()
        yield from zip(host_os.child_pids(pid, budget.processes), repeat(pid))
        return
    with os.scandir(PROC / str(pid) / "task") as tasks:
        for task in tasks:
            budget.processes -= 1
            if budget.processes < 0:
                raise ValueError("procfs entry budget exhausted")
            children = budget.read(Path(task.path) / "children")
            for child in children.split():
                yield int(child), pid


def process_tree(
    root: ProcessIdentity, budget: Budget
) -> dict[ProcessIdentity, CpuTicks]:
    pending = [(root.pid, 0)]
    members: dict[ProcessIdentity, CpuTicks] = {}
    while pending:
        budget.processes -= 1
        budget.check()
        if budget.processes < 0:
            raise ValueError("procfs entry budget exhausted")
        pid, parent = pending.pop()
        ident, ppid, cpu = process_stat(pid, budget)
        if (
            (parent and parent != ppid)
            or (not parent and ident != root)
            or ident in members
        ):
            raise ValueError("unverified ancestry")
        members[ident] = cpu
        pending.extend(_children(pid, budget))
    for member in members:
        if process_stat(member.pid, budget)[0] != member:
            raise ValueError("process changed")
    return members


@dataclass
class _ProbeTree:
    budget: Budget
    evidence: dict[str, FileMetadata | None]

    def scan(self, folder: int, label: str, depth: int) -> None:
        with os.scandir(folder) as entries:
            for item in entries:
                self.budget.entries -= 1
                self.visit(folder, (item.name,), f"{label}/{item.name}", depth + 1)

    def visit(self, fd: int, parts: tuple[str, ...], label: str, depth: int) -> None:
        self.budget.probes -= 1
        self.budget.check()
        if min(self.budget.probes, self.budget.entries) < 0:
            raise ValueError("probe limit exhausted")
        name = parts[0]
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            self.evidence[label] = None
            return
        if stat.S_ISREG(info.st_mode) and len(parts) == 1:
            self.evidence[label] = FileMetadata(
                info.st_ino, info.st_size, info.st_mtime_ns
            )
            return
        if not stat.S_ISDIR(info.st_mode) or depth > 2:
            raise ValueError("unsupported probe")
        folder = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        try:
            if len(parts) > 1:
                self.visit(folder, parts[1:], label, depth)
                return
            self.evidence[label] = FileMetadata(
                info.st_ino, info.st_size, info.st_mtime_ns
            )
            self.scan(folder, label, depth)
        finally:
            os.close(folder)


def probe_files(
    base: Path, probes: list[str], budget: Budget
) -> dict[str, FileMetadata | None]:
    evidence: dict[str, FileMetadata | None] = {}

    tree = _ProbeTree(budget, evidence)
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for probe in probes:
            tree.visit(fd, Path(probe).parts, probe, 0)
    finally:
        os.close(fd)
    return evidence


def parse_list(value: object) -> list[object]:
    if not is_list(value):
        raise ValueError("invalid sample")
    return value


def parse_probes(value: object) -> list[str]:
    probes = [str(v) for v in parse_list(value)]
    if not 1 <= len(probes) <= 4:
        raise ValueError("select one to four worktree-relative probes")
    for probe in probes:
        path = Path(probe)
        if (
            not path.parts
            or path.is_absolute()
            or ".." in path.parts
            or str(path) != probe
            or len(path.parts) > 32
        ):
            raise ValueError("invalid relative probe")
    return probes
