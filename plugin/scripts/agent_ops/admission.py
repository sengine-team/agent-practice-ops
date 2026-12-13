"""RAM-based local worker admission that keeps memory free for CI build slots."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard

from agent_ops.offload import meminfo_kib

GIB = 1024 * 1024 * 1024
DEFAULT_CI_SLOTS = 3
DEFAULT_CI_PEAK_GIB = 11.0
DEFAULT_MARGIN_GIB = 4.0
DEFAULT_WORKER_RAM_GIB = 1.5
DEFAULT_PENDING_WINDOW_S = 180.0


@dataclass(frozen=True)
class AdmissionLimits:
    """Memory a new local worker needs and the CI reserve it must leave free."""

    worker_ram_gib: float = DEFAULT_WORKER_RAM_GIB
    ci_slots: int = DEFAULT_CI_SLOTS
    ci_peak_gib: float = DEFAULT_CI_PEAK_GIB
    margin_gib: float = DEFAULT_MARGIN_GIB
    reserve_override_gib: float | None = None
    pending_window_s: float = DEFAULT_PENDING_WINDOW_S

    @property
    def reserve_gib(self) -> float:
        """CI slots times one CI run's peak, plus the safety margin."""
        if self.reserve_override_gib is not None:
            return self.reserve_override_gib
        return self.ci_slots * self.ci_peak_gib + self.margin_gib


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


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _number(table: dict[str, object], key: str, fallback: float) -> float:
    raw = table.get(key)
    if isinstance(raw, bool) or not isinstance(raw, int | float) or raw < 0:
        return fallback
    return float(raw)


def load_limits(path: Path) -> AdmissionLimits:
    """Read ``[worker_admission]`` and the slot count from ``[build_queue]``."""
    try:
        parsed: object = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return AdmissionLimits()
    if not _is_table(parsed):
        return AdmissionLimits()
    raw_admit = parsed.get("worker_admission")
    raw_queue = parsed.get("build_queue")
    admit = raw_admit if _is_table(raw_admit) else {}
    queue = raw_queue if _is_table(raw_queue) else {}
    override = _number(admit, "reserve_gib", -1.0)
    return AdmissionLimits(
        worker_ram_gib=_number(admit, "worker_ram_gib", DEFAULT_WORKER_RAM_GIB),
        ci_slots=int(_number(queue, "slots", DEFAULT_CI_SLOTS)),
        ci_peak_gib=_number(queue, "reserve_peak_gib", DEFAULT_CI_PEAK_GIB),
        margin_gib=_number(admit, "reserve_margin_gib", DEFAULT_MARGIN_GIB),
        reserve_override_gib=override if override >= 0 else None,
        pending_window_s=_number(admit, "pending_window_s", DEFAULT_PENDING_WINDOW_S),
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
