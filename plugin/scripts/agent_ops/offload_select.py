"""Auto host selection among the hosts that pass the per-host checks."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops.host_spread import Spread, load_spread
from agent_ops.offload_fit import fits, headroom, over_cap
from agent_ops.offload_policy import cursor_file, next_name, read_cursor, write_cursor

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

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

    Each host is admitted by RAM under its own cap; this machine's cap leaves the
    session floor free. Hosts at their launch ramp wait; fewer recent launches lead.
    """
    strategy, estimate = choice
    spread = load_spread(cursor_file())
    ready = _eligible(hosts, workload, probes, (estimate, spread))
    if not ready:
        fitted = (host.name for host in hosts if fits(host, workload, estimate))
        raise ValueError(_no_host_reason(fitted, workload, probes))
    chosen = _pick(ready, probes, strategy, spread.recent)
    if persist:
        write_cursor(chosen.name)
        spread.record(chosen.name)
    return chosen


def _no_host_reason(
    fitted: Iterable[str], workload: str, probes: Mapping[str, ProbeResult]
) -> str:
    names = tuple(fitted)
    blocked = [
        f"{name}: {probe.agent_ops_error}"
        for name in names
        if (probe := probes.get(name)) and probe.reachable and probe.agent_ops_error
    ]
    if blocked:
        return f"Agent Ops preflight blocked dispatch ({', '.join(blocked)})"
    lead = "no eligible offload host for" if names else "no offload host can take"
    return f"{lead} workload {workload!r}"


def _eligible(
    hosts: Sequence[OffloadHost],
    workload: str,
    probes: Mapping[str, ProbeResult],
    fit: tuple[WorkloadEstimate | None, Spread],
) -> tuple[OffloadHost, ...]:
    estimate, spread = fit
    est_ram = None if estimate is None else estimate.est_ram_gb
    ready: list[OffloadHost] = []
    for listed in hosts:
        host = listed
        if listed.local:
            host = replace(listed, max_ram_pct=spread.local_ram_cap(listed.ram_gb))
        probe = probes.get(host.name)
        if probe is None or not probe.reachable or not fits(host, workload, estimate):
            continue
        if not (over_cap(host, probe) or spread.blocked(host, probe.ram_pct, est_ram)):
            ready.append(host)
    return tuple(ready)


def _pick(
    ready: Sequence[OffloadHost],
    probes: Mapping[str, ProbeResult],
    strategy: str,
    recent: Mapping[str, int],
) -> OffloadHost:
    by_name = {host.name: host for host in ready}
    if strategy == "local_first" and "local" in by_name:
        return by_name["local"]
    if strategy == "round_robin":
        return by_name[next_name(tuple(by_name), read_cursor())]

    def rank(host: OffloadHost) -> tuple[int, float]:
        return recent.get(host.name, 0), -headroom(host, probes[host.name])

    ranked = sorted(ready, key=lambda host: (*rank(host), host.name))
    tied = tuple(host.name for host in ranked if rank(host) == rank(ranked[0]))
    if len(tied) == 1:
        return by_name[tied[0]]
    last = read_cursor()
    pick = next_name(tied, last) if last in tied else tied[0]
    return by_name[pick]
