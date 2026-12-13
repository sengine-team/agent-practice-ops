"""Auto host selection among the hosts that pass the per-host checks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.offload_fit import fits, headroom, over_cap, short_ram
from agent_ops.offload_policy import next_name, read_cursor, write_cursor

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.offload_estimate import WorkloadEstimate
    from agent_ops.offload_host import OffloadHost
    from agent_ops.offload_probe import ProbeResult


def select_auto(
    hosts: Sequence[OffloadHost],
    workload: str,
    probes: Mapping[str, ProbeResult],
    choice: tuple[str, WorkloadEstimate | None] = ("least_loaded", None),
    persist: bool = True,
) -> OffloadHost:
    """Pick one eligible host with the configured strategy.

    The local host is never capped by worker count; RAM admission decides
    whether it is a candidate at all, and its CPU cap still applies.
    """
    strategy, estimate = choice
    ready = _eligible(hosts, workload, probes, estimate)
    if not ready:
        able = any(fits(host, workload, estimate) for host in hosts)
        lead = "no eligible offload host for" if able else "no offload host can take"
        raise ValueError(f"{lead} workload {workload!r}")
    chosen = _pick(ready, probes, strategy)
    if persist:
        write_cursor(chosen.name)
    return chosen


def _eligible(
    hosts: Sequence[OffloadHost],
    workload: str,
    probes: Mapping[str, ProbeResult],
    estimate: WorkloadEstimate | None,
) -> tuple[OffloadHost, ...]:
    ready: list[OffloadHost] = []
    for host in hosts:
        if not fits(host, workload, estimate):
            continue
        probe = probes.get(host.name)
        if probe is None or not probe.reachable or over_cap(host, probe):
            continue
        if not host.local and short_ram(host, estimate, probe):
            continue
        ready.append(host)
    return tuple(ready)


def _pick(
    ready: Sequence[OffloadHost],
    probes: Mapping[str, ProbeResult],
    strategy: str,
) -> OffloadHost:
    by_name = {host.name: host for host in ready}
    if strategy == "local_first" and "local" in by_name:
        return by_name["local"]
    if strategy == "round_robin":
        return by_name[next_name(tuple(by_name), read_cursor())]
    ranked = sorted(
        ready,
        key=lambda host: (-headroom(host, probes[host.name]), host.name),
    )
    best = headroom(ranked[0], probes[ranked[0].name])
    tied = tuple(
        host.name for host in ranked if headroom(host, probes[host.name]) == best
    )
    if len(tied) == 1:
        return by_name[tied[0]]
    last = read_cursor()
    pick = next_name(tied, last) if last in tied else tied[0]
    return by_name[pick]
