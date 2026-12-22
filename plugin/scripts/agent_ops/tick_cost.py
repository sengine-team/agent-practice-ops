"""Rank cumulative CPU in an exported journalctl -o cat window."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from agent_ops.tick_runner import STEPS

if TYPE_CHECKING:
    from collections.abc import Iterable

_NAMES = {"preload", *(step.name for step in STEPS)}
_LINE = re.compile(
    rb"agent_ops_tick step=([a-z_]+) outcome=(exit|signal|error) "
    rb"code=([0-9]{1,3}) elapsed_ms=([0-9]{1,18}) "
    rb"cpu_ms=([0-9]{1,18}) max_rss_kib=([0-9]{1,18})"
    rb"(?: before_bytes=([0-9]{1,20}) after_bytes=([0-9]{1,20})"
    rb" sampled_bytes=([0-9]{1,20}) anon_bytes=([0-9]{1,20}) file_bytes=([0-9]{1,20}))?"
)


@dataclass
class _Totals:
    count: int = 0
    failures: int = 0
    cpu_ms: int = 0
    elapsed_ms: int = 0
    max_rss_kib: int = 0


def tick_fields(line: bytes) -> re.Match[bytes] | None:
    match = _LINE.fullmatch(line.rstrip(b"\r\n"))
    if not match or match[1].decode("ascii") not in _NAMES:
        return None
    if match[7] is not None and int(match[8]) < int(match[7]):
        return None
    return match


def tick_cost(lines: Iterable[bytes]) -> dict[str, object]:
    """Sum CPU and elapsed time, keeping the largest single process peak."""
    groups: dict[str, _Totals] = defaultdict(_Totals)
    highs: dict[str, int] = {}
    samples: dict[str, dict[str, int]] = {}
    rejected = 0
    for line in lines:
        if not line.startswith(b"agent_ops_tick "):
            continue
        match = tick_fields(line)
        if not match:
            rejected += 1
            continue
        name = match[1].decode("ascii")
        if match[7] is not None:
            before, after, sampled, anon, file = (int(match[i]) for i in range(7, 12))
            if after > before:
                highs[name] = max(highs.get(name, 0), after)
            if sampled > samples.get(name, {}).get("current", 0):
                samples[name] = {"current": sampled, "anon": anon, "file": file}
        group = groups[name]
        group.count += 1
        group.failures += int(match[2] != b"exit" or int(match[3]) != 0)
        group.elapsed_ms += int(match[4])
        group.cpu_ms += int(match[5])
        group.max_rss_kib = max(group.max_rss_kib, int(match[6]))
    if not groups:
        raise ValueError(
            "No tick samples. Export the tick service journal with -o cat."
        )
    ranked = sorted(groups, key=lambda name: (-groups[name].cpu_ms, name))
    return {
        "rejected": rejected,
        "cpu_ms": sum(group.cpu_ms for group in groups.values()),
        "new_service_high_bytes": highs,
        "largest_sample_bytes": samples,
        "steps": [{"step": name, **asdict(groups[name])} for name in ranked],
    }
