"""How auto dispatch spreads workers over hosts and keeps big GPU work on main.

Caps this machine's RAM so the session floor stays free, admits offload hosts by
RAM under their own cap, keeps GPU work larger than an offload host's VRAM on
this machine, and limits how many workers each host takes inside the pending
window so every host ramps up slowly.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, TypeGuard

from agent_ops.worker_limits import (
    AdmissionLimits,
    host_file,
    is_num,
    is_table,
    load_limits,
)

DEFAULT_GPU_GIB = 6.0
LAUNCHES_NAME = "offload_launches.json"


class Host(Protocol):
    """The host fields placement reads; ``OffloadHost`` satisfies it."""

    @property
    def name(self) -> str: ...
    @property
    def local(self) -> bool: ...
    @property
    def has_gpu(self) -> bool: ...
    @property
    def gpu_vram_gb(self) -> int | None: ...
    @property
    def ram_gb(self) -> int | None: ...
    @property
    def max_ram_pct(self) -> int: ...


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def gpu_need(flag: object, gib: object = None) -> float:
    """GPU memory in GiB a dispatch needs; 0 for none, the default for a bare ``--gpu``."""
    if is_num(gib) and gib > 0:
        return float(gib)
    if flag is True:
        return DEFAULT_GPU_GIB
    return float(flag) if is_num(flag) and flag > 0 else 0.0


def gpu_short(host: Host, gpu_gib: float) -> bool:
    """True when ``host`` cannot hold ``gpu_gib`` of GPU memory.

    This machine takes any GPU work. An offload host takes only work that fits
    its ``gpu_vram_gb``, so with the laptop at 8 GB only work over 8 GiB stays here.
    """
    if gpu_gib <= 0:
        return False
    if not host.has_gpu:
        return True
    return not host.local and (host.gpu_vram_gb is None or gpu_gib > host.gpu_vram_gb)


def ram_short(host: Host, ram_pct: float, need_gib: float) -> bool:
    """True when RAM still free under the host's ``max_ram_pct`` is below ``need_gib``."""
    if host.ram_gb is None:
        return False
    return host.ram_gb * (host.max_ram_pct - ram_pct) / 100.0 < need_gib


@dataclass(frozen=True)
class Spread:
    """Admission limits plus each host's launches inside the pending window."""

    limits: AdmissionLimits = field(default_factory=AdmissionLimits)
    recent: dict[str, int] = field(default_factory=dict[str, int])
    launches: Path | None = None

    def local_ram_cap(self, ram_gb: int | None) -> int:
        """This machine's RAM cap in percent: everything but the session floor."""
        if not ram_gb:
            return 100
        return max(0, int(100.0 * (ram_gb - self.limits.floor_gib) / ram_gb))

    def blocked(self, host: Host, ram_pct: float, est_ram_gb: int | None) -> bool:
        """True at the ramp limit, or for an offload host short of RAM for one more."""
        launched = self.recent.get(host.name, 0)
        ramp = self.limits.ramp_launches
        if ramp and launched >= ramp:
            return True
        if host.local or est_ram_gb is None:
            return False
        need = est_ram_gb + self.limits.worker_ram_gib * (launched + 1)
        return ram_short(host, ram_pct, need)

    def record(self, name: str, now: float | None = None) -> None:
        """Stamp one auto placement on ``name``; stamps past the window drop."""
        if self.launches is not None:
            at = time.time() if now is None else now
            _record(self.launches, name, at, self.limits.pending_window_s)


def load_spread(cursor: Path, now: float | None = None) -> Spread:
    """Read limits from host.toml and count launches per host next to ``cursor``."""
    limits = load_limits(host_file())
    launches = cursor.with_name(LAUNCHES_NAME)
    at = time.time() if now is None else now
    recent = {
        name: sum(1 for t in times if 0 <= at - t < limits.pending_window_s)
        for name, times in _read(launches).items()
    }
    return Spread(limits, recent, launches)


def _record(launches: Path, name: str, now: float, window_s: float) -> None:
    launches.parent.mkdir(parents=True, exist_ok=True)
    with launches.with_name(f"{launches.name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        kept = {
            host: [t for t in times if 0 <= now - t < window_s]
            for host, times in _read(launches).items()
        }
        kept[name] = [*kept.get(name, []), now]
        fd, tmp = tempfile.mkstemp(dir=launches.parent, prefix=".launches.")
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            _ = out.write(json.dumps({k: v for k, v in kept.items() if v}) + "\n")
        _ = Path(tmp).replace(launches)


def _read(path: Path) -> dict[str, list[float]]:
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return {}
    if not is_table(raw):
        return {}
    return {
        str(name): [float(t) for t in times if is_num(t)]
        for name, times in raw.items()
        if _is_list(times)
    }
