"""``[worker_admission]`` numbers: the CI reserve, worker RAM, and the per-host ramp."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard

DEFAULT_CI_RUNS = 1
DEFAULT_CI_PEAK_GIB = 11.0
DEFAULT_MARGIN_GIB = 5.0
DEFAULT_WORKER_RAM_GIB = 0.5
DEFAULT_PENDING_WINDOW_S = 180.0
DEFAULT_RAMP_LAUNCHES = 2


@dataclass(frozen=True)
class AdmissionLimits:
    """Memory a new worker needs, the CI reserve, and the per-host ramp."""

    worker_ram_gib: float = DEFAULT_WORKER_RAM_GIB
    ci_runs: int = DEFAULT_CI_RUNS
    ci_peak_gib: float = DEFAULT_CI_PEAK_GIB
    margin_gib: float = DEFAULT_MARGIN_GIB
    reserve_override_gib: float | None = None
    pending_window_s: float = DEFAULT_PENDING_WINDOW_S
    ramp_launches: int = DEFAULT_RAMP_LAUNCHES

    @property
    def reserve_gib(self) -> float:
        """Reserved CI runs times one run's peak, plus the margin: 1 x 11 + 5 = 16."""
        if self.reserve_override_gib is not None:
            return self.reserve_override_gib
        return self.ci_runs * self.ci_peak_gib + self.margin_gib


def host_file() -> Path:
    """Return ``${XDG_CONFIG_HOME:-$HOME/.config}/agent-practice/host.toml``."""
    raw = os.environ.get("XDG_CONFIG_HOME")
    base = Path(raw) if raw else Path(os.environ.get("HOME") or Path.home()) / ".config"
    return base / "agent-practice" / "host.toml"


def is_table(value: object) -> TypeGuard[dict[str, object]]:
    """Narrow a parsed TOML or JSON value to a table."""
    return isinstance(value, dict)


def is_num(raw: object) -> TypeGuard[int | float]:
    """True for an int or float that is not a bool."""
    return isinstance(raw, int | float) and not isinstance(raw, bool)


def _number(table: dict[str, object], key: str, fallback: float) -> float:
    raw = table.get(key)
    return float(raw) if is_num(raw) and raw >= 0 else fallback


def load_limits(path: Path) -> AdmissionLimits:
    """Read ``[worker_admission]`` and the CI run peak from ``[build_queue]``."""
    try:
        parsed: object = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return AdmissionLimits()
    raw_admit = parsed.get("worker_admission") if is_table(parsed) else None
    raw_queue = parsed.get("build_queue") if is_table(parsed) else None
    admit = raw_admit if is_table(raw_admit) else {}
    queue = raw_queue if is_table(raw_queue) else {}
    override = _number(admit, "reserve_gib", -1.0)
    return AdmissionLimits(
        worker_ram_gib=_number(admit, "worker_ram_gib", DEFAULT_WORKER_RAM_GIB),
        ci_runs=int(_number(admit, "reserve_ci_runs", DEFAULT_CI_RUNS)),
        ci_peak_gib=_number(queue, "reserve_peak_gib", DEFAULT_CI_PEAK_GIB),
        margin_gib=_number(admit, "reserve_margin_gib", DEFAULT_MARGIN_GIB),
        reserve_override_gib=override if override >= 0 else None,
        pending_window_s=_number(admit, "pending_window_s", DEFAULT_PENDING_WINDOW_S),
        ramp_launches=int(_number(admit, "ramp_launches", DEFAULT_RAMP_LAUNCHES)),
    )
