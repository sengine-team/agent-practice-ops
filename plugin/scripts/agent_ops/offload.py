"""Portable offload hosts from the local Agent Practice host.toml."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import is_list
from agent_ops.offload_estimate import WorkloadEstimate as WorkloadEstimate
from agent_ops.offload_estimate import estimate_workload as estimate_workload
from agent_ops.offload_local import local_host as local_host
from agent_ops.offload_local import probe_local as probe_local
from agent_ops.offload_parse import parse_host
from agent_ops.offload_policy import OffloadPolicy as OffloadPolicy
from agent_ops.offload_policy import load_policy as load_policy_file
from agent_ops.offload_probe import ProbeResult as ProbeResult
from agent_ops.offload_probe import probe_host as probe_host
from agent_ops.offload_select import headroom as headroom
from agent_ops.offload_select import over_cap as over_cap
from agent_ops.offload_select import refusal as refusal
from agent_ops.offload_select import select_auto as select_auto
from agent_ops.offload_select import short_ram as short_ram
from agent_ops.offload_select import unfit as unfit
from agent_ops.offload_toggle import set_enabled as toggle_enabled
from agent_ops.offload_workspace import cleanup_workspaces as cleanup_workspaces
from agent_ops.offload_workspace import prepare_workspace as prepare_workspace

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import CommandResult, Runner

_MODE_WORKLOAD = {
    "build": "build",
    "investigate": "investigate",
    "review": "review",
    "garden": "garden",
    "release": "build",
}


@dataclass(frozen=True)
class OffloadHost:
    """One ``[[offload]]`` entry from the local host config."""

    name: str
    ssh_host: str
    enabled: bool = True
    herdr_machine: str = ""
    cpu_cores: int | None = None
    ram_gb: int | None = None
    has_gpu: bool = False
    gpu_vram_gb: int | None = None
    max_cpu_pct: int = 100
    max_ram_pct: int = 100
    max_gpu_pct: int | None = None
    workload_classes: tuple[str, ...] = ()
    max_concurrent_workers: int = 2
    repo_root: str = ""
    workspace_root: str = ""
    workspace_retention_hours: int = 24
    workspace_max_gb: int | None = None
    local: bool = False


@dataclass(frozen=True)
class Placement:
    """Where a dispatch should launch, or why it must refuse."""

    host: OffloadHost | None
    cwd: str
    error: str
    remote: bool

    def bind(self, runner: Runner) -> Runner:
        """Prefix Herdr calls with ``--machine`` when the host names one."""
        if self.host is None:
            return runner
        return bind_herdr(self.host, runner)


def host_file() -> Path:
    """Return ``${XDG_CONFIG_HOME:-$HOME/.config}/agent-practice/host.toml``."""
    raw = os.environ.get("XDG_CONFIG_HOME")
    base = Path(raw) if raw else Path(os.environ.get("HOME") or Path.home()) / ".config"
    return base / "agent-practice" / "host.toml"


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
    raw = parsed.get("offload")
    if raw is None:
        return ()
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
    launch: tuple[Path | None, bool, bool] = (None, True, False),
    persist: bool = True,
) -> Placement:
    """Resolve ``--machine`` into a launch placement or a refusal."""
    local_repo, probe, gpu = launch
    repo = local_repo or Path()
    estimate = estimate_workload(repo, mode, workload, gpu=gpu)
    work = estimate.workload_class
    if machine in {"", "local"}:
        return Placement(None, "", "", False)
    hosts = load_hosts()
    if machine == "auto":
        return _place_auto(hosts, work, repo, (probe, persist), estimate)
    host = next((item for item in hosts if item.name == machine), None)
    if host is None:
        return Placement(None, "", f"unknown offload host {machine!r}", False)
    reason = refusal(host, work)
    if reason:
        return Placement(host, "", reason, True)
    if unfit(host, estimate):
        return Placement(
            host, "", f"offload host {host.name!r} cannot take this workload", True
        )
    return _place_named(host, local_repo, probe, estimate)


def host_view(host: OffloadHost, probe: ProbeResult | None = None) -> dict[str, object]:
    """JSON-ready view of one configured host."""
    row: dict[str, object] = {
        "name": host.name,
        "enabled": host.enabled,
        "ssh_host": host.ssh_host,
        "herdr_machine": host.herdr_machine,
        "cpu_cores": host.cpu_cores,
        "ram_gb": host.ram_gb,
        "has_gpu": host.has_gpu,
        "gpu_vram_gb": host.gpu_vram_gb,
        "max_cpu_pct": host.max_cpu_pct,
        "max_ram_pct": host.max_ram_pct,
        "max_gpu_pct": host.max_gpu_pct,
        "workload_classes": list(host.workload_classes),
        "max_concurrent_workers": host.max_concurrent_workers,
        "repo_root": host.repo_root,
        "workspace_root": host.workspace_root,
        "workspace_retention_hours": host.workspace_retention_hours,
        "workspace_max_gb": host.workspace_max_gb,
    }
    if probe is not None:
        row["reachable"] = probe.reachable
        row["cpu_pct"] = probe.cpu_pct
        row["ram_pct"] = probe.ram_pct
        row["workers"] = probe.workers if probe.workers_ok else None
        row["probe_error"] = probe.error
        if probe.reachable:
            row["cpu_headroom"] = host.max_cpu_pct - probe.cpu_pct
            row["ram_headroom"] = host.max_ram_pct - probe.ram_pct
    return row


def _place_auto(
    hosts: Sequence[OffloadHost],
    workload: str,
    local_repo: Path,
    flags: tuple[bool, bool],
    estimate: WorkloadEstimate,
) -> Placement:
    probe, persist = flags
    local = local_host(local_repo)
    candidates = (local, *hosts)
    idle = ProbeResult(True, 0.0, 0.0, 0, "")
    probes = {
        host.name: (
            idle if not probe else probe_local() if host.local else probe_host(host)
        )
        for host in candidates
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
        result = probe_host(host)
        if not result.reachable:
            return Placement(
                host, "", f"offload host {host.name!r} is unreachable", True
            )
        cap = over_cap(host, result)
        if cap:
            return Placement(host, "", cap, True)
        if short_ram(host, estimate, result):
            return Placement(
                host, "", f"offload host {host.name!r} cannot take this workload", True
            )
    return _placed(host, local_repo)


def _placed(host: OffloadHost, local_repo: Path | None) -> Placement:
    if not host.repo_root:
        return Placement(host, "", f"offload host {host.name!r} has no repo_root", True)
    if not host.herdr_machine:
        return Placement(
            host, "", f"offload host {host.name!r} has no herdr_machine", True
        )
    _ = local_repo
    return Placement(host, launch_cwd(host, Path()), "", True)
