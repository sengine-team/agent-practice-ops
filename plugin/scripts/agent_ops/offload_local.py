"""Local host candidate and in-process CPU/RAM probe."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.commands import make_runner
from agent_ops.offload_probe import PROBE_BODY, ProbeResult, parse_probe

if TYPE_CHECKING:
    from agent_ops.offload_host import OffloadHost

LOCAL_NAME = "local"
_CLASSES = (
    "build",
    "ci",
    "fuzz",
    "gpu",
    "investigate",
    "review",
    "garden",
    "docs",
    "triage",
)


def local_host(repo: Path) -> OffloadHost:
    """Return this machine as a first-class auto candidate."""
    from agent_ops.offload_host import OffloadHost

    return OffloadHost(
        name=LOCAL_NAME,
        ssh_host="",
        cpu_cores=os.cpu_count(),
        ram_gb=_ram_gb(),
        workload_classes=_CLASSES,
        repo_root=str(repo),
        local=True,
        has_gpu=_has_gpu(),
    )


def probe_local() -> ProbeResult:
    """Read local CPU, RAM, and Herdr worker count."""
    done = subprocess.run(
        ["python3", "-c", PROBE_BODY],
        check=False,
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        return ProbeResult(
            False, 0.0, 0.0, 0, done.stderr.strip() or "local probe failed"
        )
    return parse_probe(done.stdout)


def _ram_gb() -> int | None:
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) < 2 or not parts[1].isdigit():
                return None
            return max(1, int(parts[1]) // (1024 * 1024))
    return None


def _has_gpu() -> bool:
    return Path("/dev/nvidia0").exists()


def repo_name(repo: Path) -> str:
    """Return the canonical root directory name of a local Git repository."""
    git = make_runner("git")
    common = git(
        ["-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"]
    )
    if common.returncode == 0:
        found = Path(common.stdout.strip())
        if found.name == ".git" and found.parent.name:
            return found.parent.name
    top = git(["-C", str(repo), "rev-parse", "--show-toplevel"])
    if top.returncode == 0 and top.stdout.strip():
        return Path(top.stdout.strip()).name
    return repo.resolve().name


def clone_url(repo: Path) -> str:
    """Return the preferred remote URL (origin, fork, upstream, or first) for cloning."""
    git = make_runner("git")
    listed = git(["-C", str(repo), "remote"])
    if listed.returncode != 0:
        return ""
    remotes = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    ordered = [name for name in ("origin", "fork", "upstream") if name in remotes]
    ordered.extend(name for name in remotes if name not in ordered)
    for name in ordered:
        done = git(["-C", str(repo), "remote", "get-url", "--", name])
        url = done.stdout.strip()
        if done.returncode == 0 and url:
            return url
    return ""
