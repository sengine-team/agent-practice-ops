"""Per-host checks: workload refusal, fit, live RAM, headroom, and capacity caps."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.host_spread import gpu_short, ram_short

if TYPE_CHECKING:
    from agent_ops.offload_estimate import WorkloadEstimate
    from agent_ops.offload_host import OffloadHost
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
    if gpu_short(host, estimate.gpu_gib):
        return True
    if host.ram_gb is not None and host.ram_gb < estimate.est_ram_gb:
        return True
    return bool(
        estimate.cpu_heavy and host.cpu_cores is not None and host.cpu_cores < 4
    )


def short_ram(
    host: OffloadHost, estimate: WorkloadEstimate | None, probe: ProbeResult
) -> bool:
    """True when RAM free under the host's cap is below the estimate."""
    return estimate is not None and ram_short(host, probe.ram_pct, estimate.est_ram_gb)


def headroom(host: OffloadHost, probe: ProbeResult) -> float:
    """Return remaining CPU/RAM capacity under the host caps."""
    return min(host.max_cpu_pct - probe.cpu_pct, host.max_ram_pct - probe.ram_pct)


def over_cap(host: OffloadHost, probe: ProbeResult) -> str:
    """Return a readiness or capacity refusal, or empty when the host can launch.

    RAM admits workers; an optional ``max_concurrent_workers`` is only a ceiling.
    """
    if probe.agent_ops_error:
        return f"Agent Ops preflight failed on {host.name}: {probe.agent_ops_error}"
    caps = (
        ("CPU", probe.cpu_pct, host.max_cpu_pct),
        ("RAM", probe.ram_pct, host.max_ram_pct),
        ("GPU", probe.gpu_pct, host.max_gpu_pct),
    )
    for label, used, limit in caps:
        if used is not None and limit is not None and used >= limit:
            return (
                f"offload host {host.name!r} is over its {label} cap "
                f"({used:.0f}% >= {limit}%)"
            )
    if host.local or host.max_concurrent_workers is None:
        return ""
    if not probe.workers_ok:
        return f"offload host {host.name!r} worker count is unknown"
    if probe.workers >= host.max_concurrent_workers:
        return (
            f"offload host {host.name!r} is at max_concurrent_workers "
            f"({host.max_concurrent_workers})"
        )
    return ""


def fits(host: OffloadHost, workload: str, estimate: WorkloadEstimate | None) -> bool:
    """True when the host could take the workload once it has room."""
    usable = host.local or bool(host.repo_root and host.herdr_machine)
    return usable and not (refusal(host, workload) or unfit(host, estimate))
