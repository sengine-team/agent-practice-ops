"""SSH CPU and RAM probe for one offload host."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import offload_guard
from agent_ops.commands import make_runner
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.offload_host import OffloadHost

PROBE_BODY = (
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
    'str(a.get("name","")).startswith("ao-") and '
    'str(a.get("agent_status","")).strip().lower()=="working") '
    "if isinstance(agents,list) else None;"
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
_PROBE = "python3 -c '" + PROBE_BODY + "'"


@dataclass(frozen=True)
class ProbeResult:
    """Live SSH reachability and current CPU/RAM use for one host."""

    reachable: bool
    cpu_pct: float
    ram_pct: float
    workers: int
    error: str
    workers_ok: bool = True
    gpu_pct: float | None = None


def probe_host(host: OffloadHost, ssh: Runner | None = None) -> ProbeResult:
    """Check the SSH master first, then ask for CPU and RAM over ``peer-ssh``."""
    if why := offload_guard.master_error(host.name, host.ssh_host, ssh):
        return ProbeResult(False, 0.0, 0.0, 0, why)
    runner = make_runner(offload_guard.PEER_SSH, seconds=8.0) if ssh is None else ssh
    done = runner(
        [
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            host.ssh_host,
            _PROBE,
        ]
    )
    if done.returncode != 0:
        return ProbeResult(False, 0.0, 0.0, 0, done.stderr.strip() or "ssh failed")
    return parse_probe(done.stdout)


def parse_probe(stdout: str) -> ProbeResult:
    """Read one probe JSON payload."""
    raw = _probe_object(stdout)
    if raw is None:
        return ProbeResult(False, 0.0, 0.0, 0, "probe returned invalid JSON")
    cpu = raw.get("cpu_pct")
    ram = raw.get("ram_pct")
    workers = raw.get("workers", 0)
    if not isinstance(cpu, int | float) or not isinstance(ram, int | float):
        return ProbeResult(False, 0.0, 0.0, 0, "probe missing cpu_pct or ram_pct")
    gpu = raw.get("gpu_pct")
    gpu_pct = float(gpu) if isinstance(gpu, int | float) else None
    if isinstance(workers, int) and not isinstance(workers, bool):
        return ProbeResult(True, float(cpu), float(ram), workers, "", True, gpu_pct)
    return ProbeResult(True, float(cpu), float(ram), 0, "", False, gpu_pct)


def _probe_object(stdout: str) -> dict[str, object] | None:
    """Read a probe object, including one that follows an SSH banner."""
    raw = loads_object(stdout)
    if raw is not None:
        return raw
    start = stdout.find("{")
    end = stdout.rfind("}")
    if start < 0 or end <= start:
        return None
    return loads_object(stdout[start : end + 1])
