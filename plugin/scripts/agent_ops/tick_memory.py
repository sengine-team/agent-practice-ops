"""Attribute new service memory highs to the step active at the time."""

from __future__ import annotations

import os
import select
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Memory:
    root: Path
    initial: int
    sampled: int = 0
    anon: int = 0
    file: int = 0

    @classmethod
    def start(
        cls,
        membership: Path = Path("/proc/self/cgroup"),
        mount: Path = Path("/sys/fs/cgroup"),
    ) -> Memory | None:
        try:
            for row in membership.read_text().splitlines():
                if not row.startswith("0::/"):
                    continue
                relative = Path(row[4:])
                if (
                    relative.name != "agent-ops-tick.service"
                    or ".." in relative.parts
                    or relative.is_absolute()
                ):
                    return None
                root = mount / relative
                return cls(root, int((root / "memory.peak").read_text()))
        except (OSError, ValueError):
            return None
        return None

    def sample(self) -> None:
        current = int((self.root / "memory.current").read_text())
        if current > self.sampled:
            stat = dict(
                line.split()
                for line in (self.root / "memory.stat").read_text().splitlines()
            )
            anon, file = int(stat["anon"]), int(stat["file"])
            self.sampled, self.anon, self.file = current, anon, file

    def observe(self, pid: int) -> None:
        """Wait on the child without changing its exit status or resetting the service peak."""
        try:
            if not hasattr(os, "pidfd_open"):
                while (
                    os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    is None
                ):
                    self.sample()
                    time.sleep(0.05)
                return
            child = os.pidfd_open(pid)
            try:
                poller = select.poll()
                poller.register(child, select.POLLIN)
                self.sample()
                while not poller.poll(100):
                    self.sample()
            finally:
                os.close(child)
        except (OSError, ValueError, KeyError, AttributeError):
            return

    def fields(self) -> str:
        try:
            high = int((self.root / "memory.peak").read_text())
        except (OSError, ValueError):
            return ""
        if high < self.initial:
            return ""
        return (
            f" before_bytes={self.initial} after_bytes={high}"
            f" sampled_bytes={self.sampled} anon_bytes={self.anon} file_bytes={self.file}"
        )
