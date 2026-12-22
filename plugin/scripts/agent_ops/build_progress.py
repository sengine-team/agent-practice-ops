"""Classify pre-scoped build evidence without reading clocks, processes or files."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Mapping

_SECOND = 1_000_000_000
_MAX_GAP = 90 * _SECOND  # One minute until due, plus 30 seconds of tolerance.
_CLOCK_SKEW = _SECOND


class ProcessIdentity(NamedTuple):
    pid: int
    start_ticks: int


class CpuTicks(NamedTuple):
    user: int
    system: int


class FileMetadata(NamedTuple):
    inode: int
    size: int
    mtime_ns: int


@dataclass(frozen=True, kw_only=True)
class Observation:
    worktree: str
    boot_id: str
    root: ProcessIdentity
    # Exited means the tree is confirmed gone. Uncertain includes surviving or detached children.
    tree: Literal["live", "uncertain", "exited"]
    monotonic_ns: int
    boottime_ns: int
    wall_ns: int
    # Include only verified members and declared probes. None is a clean absence.
    cpu: Mapping[ProcessIdentity, CpuTicks]
    files: Mapping[str, FileMetadata | None]
    cpu_complete: bool
    files_complete: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "cpu", MappingProxyType(dict(self.cpu)))
        object.__setattr__(self, "files", MappingProxyType(dict(self.files)))


@dataclass(frozen=True, kw_only=True)
class Assessment:
    observation: Observation
    status: Literal["active", "quiet", "stalled", "unknown", "exited"]
    quiet_since_ns: int | None = None
    cpu_advance: tuple[ProcessIdentity, ...] = ()
    files_changed: tuple[str, ...] = ()
    cpu_covered: bool = False
    files_covered: bool = False
    crossed_threshold: bool = False


def _continuous(before: Observation, now: Observation) -> bool:
    elapsed = now.monotonic_ns - before.monotonic_ns
    boot_elapsed = now.boottime_ns - before.boottime_ns
    wall_elapsed = now.wall_ns - before.wall_ns
    old_key = (before.root, before.boot_id, before.worktree)
    new_key = (now.root, now.boot_id, now.worktree)
    same_root = before.tree == "live" and before.root in before.cpu
    timely = 0 < elapsed <= _MAX_GAP and 0 < boot_elapsed <= _MAX_GAP
    clocks_agree = (
        abs(boot_elapsed - elapsed) <= _CLOCK_SKEW
        and wall_elapsed > 0
        and abs(wall_elapsed - boot_elapsed) <= _CLOCK_SKEW
    )
    return same_root and timely and clocks_agree and old_key == new_key


def _compare_cpu(
    before: Observation, now: Observation
) -> tuple[tuple[ProcessIdentity, ...], bool]:
    advances: list[ProcessIdentity] = []
    complete = before.cpu_complete and now.cpu_complete
    covered = complete and before.cpu.keys() == now.cpu.keys()
    for identity in sorted(before.cpu.keys() & now.cpu.keys()):
        old, new = before.cpu[identity], now.cpu[identity]
        if min(old) < 0 or new.user < old.user or new.system < old.system:
            covered = False
        elif new != old:
            advances.append(identity)
    return tuple(advances), covered


def _valid_file(metadata: FileMetadata | None) -> bool:
    # Modification times can precede the Unix epoch.
    return metadata is None or min(metadata.inode, metadata.size) >= 0


def _compare_files(
    before: Observation, now: Observation
) -> tuple[tuple[str, ...], bool]:
    changed: list[str] = []
    complete = before.files_complete and now.files_complete
    covered = complete and before.files.keys() == now.files.keys()
    for path in sorted(before.files.keys() & now.files.keys()):
        old, new = before.files[path], now.files[path]
        if not (_valid_file(old) and _valid_file(new)):
            covered = False
        elif new != old:
            changed.append(path)
    return tuple(changed), covered


def evaluate(
    previous: Assessment | None, now: Observation, *, quiet_seconds: int = 1800
) -> Assessment:
    """Return the current assessment and the evidence needed by the next sample."""
    if now.tree == "exited" and not now.cpu:
        return Assessment(observation=now, status="exited")
    if now.tree != "live" or now.root not in now.cpu:
        return Assessment(observation=now, status="unknown")
    if previous is not None and not _continuous(previous.observation, now):
        previous = None
    return _assess_live(previous, now, max(1800, quiet_seconds) * _SECOND)


def _assess_live(
    previous: Assessment | None, now: Observation, threshold_ns: int
) -> Assessment:
    cpu_covered = now.cpu_complete and all(min(t) >= 0 for t in now.cpu.values())
    files_covered = now.files_complete and all(map(_valid_file, now.files.values()))
    baseline = now.monotonic_ns if cpu_covered and files_covered else None
    cpu_advance: tuple[ProcessIdentity, ...] = ()
    changed: tuple[str, ...] = ()
    prior_quiet = None
    prior_status = None
    if previous is not None:
        cpu_advance, cpu_covered = _compare_cpu(previous.observation, now)
        changed, files_covered = _compare_files(previous.observation, now)
        prior_quiet, prior_status = previous.quiet_since_ns, previous.status
    status: Literal["active", "quiet", "stalled", "unknown"] = "unknown"
    if cpu_advance or changed:
        status = "active"
    elif baseline is not None and cpu_covered and files_covered:
        if prior_quiet is not None:
            baseline = prior_quiet
        status = "stalled" if now.monotonic_ns - baseline >= threshold_ns else "quiet"
    return Assessment(
        observation=now,
        status=status,
        quiet_since_ns=baseline,
        cpu_advance=cpu_advance,
        files_changed=changed,
        cpu_covered=cpu_covered,
        files_covered=files_covered,
        crossed_threshold=status == "stalled" and prior_status != "stalled",
    )
