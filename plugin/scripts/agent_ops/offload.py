"""Portable offload hosts from the local Agent Practice host.toml."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import offload_host, offload_return, release_drift
from agent_ops.host_spread import gpu_need as gpu_need
from agent_ops.jsontypes import is_list
from agent_ops.offload_estimate import WorkloadEstimate as WorkloadEstimate
from agent_ops.offload_estimate import estimate_workload as estimate_workload
from agent_ops.offload_fit import fits
from agent_ops.offload_fit import headroom as headroom
from agent_ops.offload_fit import over_cap as over_cap
from agent_ops.offload_fit import refusal as refusal
from agent_ops.offload_fit import short_ram as short_ram
from agent_ops.offload_fit import unfit as unfit
from agent_ops.offload_local import local_host as local_host
from agent_ops.offload_local import meminfo_kib as meminfo_kib
from agent_ops.offload_local import probe_local as probe_local
from agent_ops.offload_parse import parse_host, resolve_named_host
from agent_ops.offload_policy import AUTO_MACHINES, auto_candidates
from agent_ops.offload_policy import OFFLOAD_ONLY as OFFLOAD_ONLY
from agent_ops.offload_policy import OffloadPolicy as OffloadPolicy
from agent_ops.offload_policy import load_policy as load_policy_file
from agent_ops.offload_probe import ProbeResult as ProbeResult
from agent_ops.offload_probe import probe_host as probe_host
from agent_ops.offload_select import select_auto as select_auto
from agent_ops.offload_sync import LaunchRefusedError as LaunchRefusedError
from agent_ops.offload_sync import prepare_warm as prepare_warm
from agent_ops.offload_sync import sync_warm as sync_warm
from agent_ops.offload_toggle import set_enabled as toggle_enabled
from agent_ops.offload_workspace import cleanup_workspaces as cleanup_workspaces
from agent_ops.offload_workspace import prepare_workspace as prepare_workspace
from agent_ops.offload_workspace import require_hook as require_hook
from agent_ops.worker_limits import AdmissionLimits as AdmissionLimits
from agent_ops.worker_limits import host_file as host_file
from agent_ops.worker_limits import load_limits as load_limits

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import CommandResult, Runner

OffloadHost = offload_host.OffloadHost


def return_statuses(repo: Path) -> dict[str, str]:
    rows = offload_return.load()
    return {r.dispatch_id: r.status for r in rows if Path(r.repo).resolve() == repo}


_MODE_WORKLOAD = {
    "build": "build",
    "investigate": "investigate",
    "review": "review",
    "garden": "garden",
    "release": "build",
}


@dataclass(frozen=True)
class Placement:
    """Where a dispatch should launch, or why it must refuse."""

    host: OffloadHost | None
    cwd: str
    error: str
    remote: bool
    keep_local_reason: str = ""

    def keep_local_note(self) -> str:
        """Format the guard reason for dispatch output."""
        return f"kept local: {self.keep_local_reason}" if self.keep_local_reason else ""

    def bind(self, runner: Runner) -> Runner:
        """Prefix Herdr calls with ``--machine`` when the host names one."""
        if self.host is None:
            return runner
        return bind_herdr(self.host, runner)


def workload_for_mode(mode: str) -> str:
    """Map a dispatch mode to its default workload class."""
    return _MODE_WORKLOAD.get(mode, mode)


def load_policy(path: Path | None = None) -> OffloadPolicy:
    """Parse ``[offload_policy]`` from the local host file."""
    return load_policy_file(host_file() if path is None else path)


def load_hosts(path: Path | None = None) -> tuple[OffloadHost, ...]:
    """Parse ``[[offload]]`` entries. A missing file yields no hosts."""
    source = host_file() if path is None else path
    if not source.is_file():
        return ()
    parsed: dict[str, object] = tomllib.loads(source.read_text(encoding="utf-8"))
    raw = parsed.get("offload", [])
    if not is_list(raw):
        raise TypeError("offload must be an array of tables")
    hosts = tuple(parse_host(item) for item in raw)
    names = [host.name for host in hosts]
    if len(names) != len(set(names)):
        raise ValueError("duplicate offload host name")
    return hosts


def set_enabled(name: str, enabled: bool, path: Path | None = None) -> None:
    """Atomically set ``enabled`` for one named ``[[offload]]`` host."""
    toggle_enabled(host_file() if path is None else path, name, enabled)


def bind_herdr(host: OffloadHost, runner: Runner) -> Runner:
    """Return a Herdr runner that targets ``herdr_machine`` when set."""
    machine = host.herdr_machine
    if not machine:
        return runner

    def run(args: Sequence[str]) -> CommandResult:
        return runner(["--machine", machine, *args])

    return run


def launch_cwd(host: OffloadHost, local_repo: Path) -> str:
    """Use the host ``repo_root``. ``local_repo`` is unused for remote launches."""
    _ = local_repo
    return host.repo_root


def placement(
    machine: str,
    workload: str,
    mode: str,
    launch: tuple[Path | None, bool, float] = (None, True, 0.0),
    persist: bool = True,
) -> Placement:
    """Resolve ``--machine`` into a launch placement or a refusal."""
    local_repo, probe, gpu = launch
    repo = local_repo or Path()
    estimate = estimate_workload(repo, mode, workload, gpu=gpu)
    work = estimate.workload_class
    if machine in {"", "local"}:
        return Placement(None, "", "", False)
    if machine in AUTO_MACHINES:
        candidates = auto_candidates(machine, local_host(repo), load_hosts())
        return _place_auto(candidates, work, repo, (probe, persist), estimate)
    try:
        host = resolve_named_host(machine, load_hosts())
    except ValueError as exc:
        return Placement(None, "", str(exc), False)
    reason = refusal(host, work)
    if reason:
        return Placement(host, "", reason, True)
    if unfit(host, estimate):
        why = f"offload host {host.name!r} cannot take this workload"
        return Placement(host, "", why, True)
    return _place_named(host, local_repo, probe, estimate)


_HOST_FIELDS = (
    "name",
    "enabled",
    "ssh_host",
    "herdr_machine",
    "cpu_cores",
    "ram_gb",
    "has_gpu",
    "gpu_vram_gb",
    "max_cpu_pct",
    "max_ram_pct",
    "max_gpu_pct",
    "max_concurrent_workers",
    "repo_root",
    "workspace_root",
    "workspace_retention_hours",
    "workspace_max_gb",
    "keep_warm_repos",
    "sync_on_dispatch",
)


def host_view(host: OffloadHost, probe: ProbeResult | None = None) -> dict[str, object]:
    """JSON-ready view of one configured host."""
    row: dict[str, object] = {name: getattr(host, name) for name in _HOST_FIELDS}
    row["workload_classes"] = list(host.workload_classes)
    if probe is None:
        return row
    row["reachable"] = probe.reachable
    row["cpu_pct"] = probe.cpu_pct
    row["ram_pct"] = probe.ram_pct
    row["workers"] = probe.workers if probe.workers_ok else None
    row["probe_error"] = probe.error
    row["agent_ops_error"] = probe.agent_ops_error
    if probe.reachable:
        row["cpu_headroom"] = host.max_cpu_pct - probe.cpu_pct
        row["ram_headroom"] = host.max_ram_pct - probe.ram_pct
    return row


def _place_auto(
    candidates: Sequence[OffloadHost],
    workload: str,
    local_repo: Path,
    flags: tuple[bool, bool],
    estimate: WorkloadEstimate,
) -> Placement:
    probe, persist = flags
    idle = ProbeResult(True, 0.0, 0.0, 0, "")
    probes = {
        host.name: (
            idle
            if not probe
            else probe_local()
            if host.local
            else probe_host(host).refused(
                release_drift.dispatch_refusal, (host.name, host.ssh_host)
            )
        )
        for host in candidates
        if fits(host, workload, estimate)
    }
    try:
        host = select_auto(
            candidates,
            workload,
            probes,
            (load_policy().strategy, estimate),
            persist,
        )
    except ValueError as exc:
        return Placement(None, "", str(exc), False)
    if host.local:
        return Placement(host, "", "", False)
    return _placed(host, local_repo)


def _place_named(
    host: OffloadHost,
    local_repo: Path | None,
    probe: bool,
    estimate: WorkloadEstimate,
) -> Placement:
    if probe:
        result = probe_host(host).refused(
            release_drift.dispatch_refusal, (host.name, host.ssh_host)
        )
        if not result.reachable:
            return Placement(host, "", result.down_reason(host.name), True)
        cap = over_cap(host, result)
        if cap:
            return Placement(host, "", cap, True)
        if short_ram(host, estimate, result):
            why = f"offload host {host.name!r} cannot take this workload"
            return Placement(host, "", why, True)
    return _placed(host, local_repo)


def _placed(host: OffloadHost, local_repo: Path | None) -> Placement:
    if not host.repo_root:
        return Placement(host, "", f"offload host {host.name!r} has no repo_root", True)
    if not host.herdr_machine:
        why = f"offload host {host.name!r} has no herdr_machine"
        return Placement(host, "", why, True)
    _ = local_repo
    return Placement(host, launch_cwd(host, Path()), "", True)
