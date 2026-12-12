"""Workload refusal, capacity caps, and auto host selection."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.offload_policy import next_name, read_cursor, write_cursor

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.offload import OffloadHost
    from agent_ops.offload_estimate import WorkloadEstimate
    from agent_ops.offload_probe import ProbeResult


def refusal(host: OffloadHost, workload: str) -> str:
    """Return a refusal reason, or empty when the host may take ``workload``."""
    if not host.enabled:
        return f"offload host {host.name!r} is disabled"
    if workload not in host.workload_classes:
        allowed = ", ".join(host.workload_classes) or "none"
        return (
            f"offload host {host.name!r} does not allow workload {workload!r} "
            f"(allowed: {allowed})"
        )
    if workload == "gpu" and not host.has_gpu:
        return f"offload host {host.name!r} has no GPU for workload 'gpu'"
    return ""


def unfit(host: OffloadHost, estimate: WorkloadEstimate | None) -> bool:
    """True when the host cannot take this estimate's RAM, CPU, or GPU needs."""
    if estimate is None:
        return False
    if estimate.needs_gpu and not host.has_gpu:
        return True
    if host.ram_gb is not None and host.ram_gb < estimate.est_ram_gb:
        return True
    return bool(
        estimate.cpu_heavy and host.cpu_cores is not None and host.cpu_cores < 4
    )


def short_ram(
    host: OffloadHost, estimate: WorkloadEstimate | None, probe: ProbeResult
) -> bool:
    """True when live free RAM is below the estimate."""
    if estimate is None or host.ram_gb is None:
        return False
    free = host.ram_gb * (100.0 - probe.ram_pct) / 100.0
    return free < estimate.est_ram_gb


def headroom(host: OffloadHost, probe: ProbeResult) -> float:
    """Return remaining CPU/RAM capacity under the host caps."""
    return min(host.max_cpu_pct - probe.cpu_pct, host.max_ram_pct - probe.ram_pct)


def over_cap(host: OffloadHost, probe: ProbeResult) -> str:
    """Return a cap refusal, or empty when the host still has room."""
    if probe.cpu_pct >= host.max_cpu_pct:
        return (
            f"offload host {host.name!r} is over its CPU cap "
            f"({probe.cpu_pct:.0f}% >= {host.max_cpu_pct}%)"
        )
    if probe.ram_pct >= host.max_ram_pct:
        return (
            f"offload host {host.name!r} is over its RAM cap "
            f"({probe.ram_pct:.0f}% >= {host.max_ram_pct}%)"
        )
    if (
        host.max_gpu_pct is not None
        and probe.gpu_pct is not None
        and probe.gpu_pct >= host.max_gpu_pct
    ):
        return (
            f"offload host {host.name!r} is over its GPU cap "
            f"({probe.gpu_pct:.0f}% >= {host.max_gpu_pct}%)"
        )
    if not probe.workers_ok:
        return f"offload host {host.name!r} worker count is unknown"
    if probe.workers >= host.max_concurrent_workers:
        return (
            f"offload host {host.name!r} is at max_concurrent_workers "
            f"({host.max_concurrent_workers})"
        )
    return ""


def select_auto(
    hosts: Sequence[OffloadHost],
    workload: str,
    probes: Mapping[str, ProbeResult],
    choice: tuple[str, WorkloadEstimate | None] = ("least_loaded", None),
    persist: bool = True,
) -> OffloadHost:
    """Pick one eligible host with the configured strategy."""
    strategy, estimate = choice
    ready = _eligible(hosts, workload, probes, estimate)
    if not ready:
        raise ValueError(f"no eligible offload host for workload {workload!r}")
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
        if refusal(host, workload) or unfit(host, estimate):
            continue
        if not host.local and (not host.repo_root or not host.herdr_machine):
            continue
        probe = probes.get(host.name)
        if probe is None or not probe.reachable or over_cap(host, probe):
            continue
        if short_ram(host, estimate, probe):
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
