"""One configured offload host record."""

from __future__ import annotations

from dataclasses import dataclass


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
    keep_warm_repos: bool = True
    sync_on_dispatch: bool = True
    local: bool = False
