"""Local host candidate and in-process CPU/RAM probe."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.offload_probe import ProbeResult, parse_probe

if TYPE_CHECKING:
    from agent_ops.offload import OffloadHost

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
_PROBE = (
    "import json,os,subprocess;"
    "load=os.getloadavg()[0];"
    "cores=os.cpu_count() or 1;"
    "cpu=min(100.0,100.0*load/cores);"
    "info={};"
    'fh=open("/proc/meminfo",encoding="utf-8");'
    "[info.__setitem__(k,int(v.split()[0])) for k,v in "
    '(line.split(":",1) for line in fh)];'
    "fh.close();"
    'total=info.get("MemTotal",1);'
    'avail=info.get("MemAvailable",0);'
    "ram=0.0 if total<=0 else 100.0*(total-avail)/total;"
    "workers=None;"
    "\ntry:\n"
    ' listed=json.loads(subprocess.check_output(["herdr","agent","list"],'
    "text=True,timeout=3));"
    ' result=listed.get("result");'
    ' agents=result.get("agents") if isinstance(result,dict) else listed.get("agents");'
    " workers=sum(1 for a in agents if isinstance(a,dict) and "
    'str(a.get("name","")).startswith("ao-")) if isinstance(agents,list) else None;'
    "\nexcept Exception:\n"
    " workers=None\n"
    "gpu=None\n"
    "try:\n"
    ' gpu=float(subprocess.check_output(["nvidia-smi","--query-gpu=utilization.gpu",'
    '"--format=csv,noheader,nounits"],text=True,timeout=2).splitlines()[0])\n'
    "except Exception:\n"
    " gpu=None\n"
    'print(json.dumps({"cpu_pct":cpu,"ram_pct":ram,"workers":workers,"gpu_pct":gpu}))'
)


def local_host(repo: Path) -> OffloadHost:
    """Return this machine as a first-class auto candidate."""
    from agent_ops.offload import OffloadHost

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
        ["python3", "-c", _PROBE],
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
