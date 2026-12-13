"""``[worker_admission]`` numbers: worker RAM, the session floor, and the per-host ramp.

A session needs no CI reserve: the agent-practice-builds build queue gates each
heavy CI or compile step on its own RAM check, so admission keeps only a floor.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard

DEFAULT_FLOOR_GIB = 2.0
DEFAULT_WORKER_RAM_GIB = 0.5
DEFAULT_PENDING_WINDOW_S = 180.0
DEFAULT_RAMP_LAUNCHES = 2


@dataclass(frozen=True)
class AdmissionLimits:
    """Memory a new worker needs, the floor left free, and the per-host ramp."""

    worker_ram_gib: float = DEFAULT_WORKER_RAM_GIB
    floor_gib: float = DEFAULT_FLOOR_GIB
    pending_window_s: float = DEFAULT_PENDING_WINDOW_S
    ramp_launches: int = DEFAULT_RAMP_LAUNCHES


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
    """Read ``[worker_admission]``; the old ``reserve_*`` keys are ignored."""
    try:
        parsed: object = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return AdmissionLimits()
    raw_admit = parsed.get("worker_admission") if is_table(parsed) else None
    admit = raw_admit if is_table(raw_admit) else {}
    return AdmissionLimits(
        worker_ram_gib=_number(admit, "worker_ram_gib", DEFAULT_WORKER_RAM_GIB),
        floor_gib=_number(admit, "floor_gib", DEFAULT_FLOOR_GIB),
        pending_window_s=_number(admit, "pending_window_s", DEFAULT_PENDING_WINDOW_S),
        ramp_launches=int(_number(admit, "ramp_launches", DEFAULT_RAMP_LAUNCHES)),
    )
