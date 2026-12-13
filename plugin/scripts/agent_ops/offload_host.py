"""One configured offload host record and SSH commit shipping."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from pathlib import Path

_SSH_SAFE = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/"
)
PEER_SSH = "peer-ssh"
"""Rides this machine's existing SSH master to a host; it never logs in."""
GIT_SSH_ENV = {"GIT_SSH_COMMAND": PEER_SSH, "GIT_SSH_VARIANT": "ssh"}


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
    max_concurrent_workers: int | None = None
    repo_root: str = ""
    workspace_root: str = ""
    workspace_retention_hours: int = 24
    workspace_max_gb: int | None = None
    keep_warm_repos: bool = True
    sync_on_dispatch: bool = True
    local: bool = False


def ship_commit(host: OffloadHost, commit: str, local_repo: Path) -> str:
    """Push ``commit`` from ``local_repo`` to ``refs/offload/<commit>`` over ``peer-ssh``."""
    if not host.ssh_host or not host.repo_root:
        return "missing ssh_host or repo_root"
    raw = host.repo_root.lstrip("/").encode("utf-8")
    enc = "".join(chr(b) if b in _SSH_SAFE else f"%{b:02X}" for b in raw)
    args = (
        "-C",
        str(local_repo),
        "push",
        "--no-tags",
        "--no-verify",
        f"ssh://{host.ssh_host}/{enc}",
        f"{commit}:refs/offload/{commit}",
    )
    done = make_runner("git", seconds=120.0, env=GIT_SSH_ENV)(args)
    return "" if done.returncode == 0 else (done.stderr.strip() or "git push failed")
