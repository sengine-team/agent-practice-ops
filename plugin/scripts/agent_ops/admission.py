"""RAM-based local worker admission that keeps memory free for one heavy CI run."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from agent_ops.offload import AdmissionLimits as AdmissionLimits
from agent_ops.offload import load_limits as load_limits
from agent_ops.offload import meminfo_kib

GIB = 1024 * 1024 * 1024


@dataclass(frozen=True)
class Verdict:
    """Whether one more local worker fits, with the numbers behind the answer."""

    admitted: bool
    available_gib: float | None
    reserve_gib: float
    worker_ram_gib: float
    pending: int = 0

    def reason(self) -> str:
        """Name the numbers in one line for the dispatch summary."""
        if self.available_gib is None:
            return "MemAvailable unreadable; local admission allowed"
        need = self.reserve_gib + self.worker_ram_gib * (self.pending + 1)
        verb = "fits" if self.admitted else "short"
        return (
            f"local RAM {verb}: MemAvailable {self.available_gib:.1f} GiB, "
            f"needs {need:.1f} GiB (CI reserve {self.reserve_gib:.1f} + "
            f"{self.pending + 1} x worker {self.worker_ram_gib:.1f})"
        )


def mem_available_gib(meminfo: Path = Path("/proc/meminfo")) -> float | None:
    """Return ``MemAvailable`` in GiB, or None when it cannot be read."""
    kib = meminfo_kib("MemAvailable", meminfo)
    return None if kib is None else kib * 1024 / GIB


def decide(
    limits: AdmissionLimits, available_gib: float | None, pending: int = 0
) -> Verdict:
    """Admit when MemAvailable minus this and pending workers still covers the reserve.

    ``pending`` counts local workers launched inside the pending window, whose
    memory MemAvailable may not show yet.
    """
    reserve = limits.reserve_gib
    if available_gib is None:
        return Verdict(True, None, reserve, limits.worker_ram_gib, pending)
    left = available_gib - limits.worker_ram_gib * (pending + 1)
    return Verdict(
        left >= reserve, available_gib, reserve, limits.worker_ram_gib, pending
    )
