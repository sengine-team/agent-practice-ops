"""SSH capacity and Agent Ops readiness probe for one offload host."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops.commands import PEER_SSH, make_runner
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops.commands import Runner
    from agent_ops.offload_host import OffloadHost

_CAPACITY = (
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
)
# A busy host can take seconds to start the CLI. With the herdr (3 s) and nvidia-smi
# (2 s) limits this stays under the 12 s SSH limit, so a hang is still reported.
_BRIEF_SECONDS = 6
_STATE = (
    'state=os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),"agent-ops")\n'
    'relay=os.environ.get("AGENT_OPS_STATE_DIR") or state\n'
    'store=os.path.join(state,"briefs")\n'
    "while not os.path.lexists(store) and os.path.dirname(store)!=store:\n"
    " store=os.path.dirname(store)\n"
    'agent_ops_error=""\n'
)
_CHECKS = (
    "except (OSError,subprocess.SubprocessError):\n"
    ' agent_ops_error="agent-ops brief add is unavailable"\n'
    "else:\n"
    " if os.path.realpath(relay)!=os.path.realpath(state):\n"
    '  agent_ops_error="Agent Ops brief writer and relay use different state directories"\n'
    " elif not (os.path.isabs(state) and os.path.isdir(store) and os.access(store,os.R_OK|os.W_OK|os.X_OK)):\n"
    '  agent_ops_error="Agent Ops brief state is inaccessible"\n'
)
_OUTPUT = (
    'print(json.dumps({"cpu_pct":cpu,"ram_pct":ram,"workers":workers,'
    '"gpu_pct":gpu,"agent_ops_error":agent_ops_error}))'
)
PROBE_BODY = _CAPACITY + 'agent_ops_error=""\n' + _OUTPUT


def probe_script(brief_seconds: float) -> str:
    """Build the remote command, giving ``brief add --help`` this long to answer."""
    brief = (
        "try:\n"
        ' subprocess.run(["agent-ops","brief","add","--help"],check=True,'
        f"timeout={brief_seconds},stdin=subprocess.DEVNULL,"
        "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
        "except subprocess.TimeoutExpired:\n"
        ' agent_ops_error="agent-ops brief add --help timed out after '
        f'{brief_seconds}s"\n'
    )
    return "python3 -c '" + _CAPACITY + _STATE + brief + _CHECKS + _OUTPUT + "'"


_PROBE = probe_script(_BRIEF_SECONDS)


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
    agent_ops_error: str = ""

    def refused(
        self, check: Callable[[Sequence[str]], str], names: Sequence[str]
    ) -> ProbeResult:
        """Return this result, marked unusable when ``check`` names a reason.

        An unreachable host is not checked: it is already unusable.
        """
        why = check(names) if self.reachable else ""
        if not why:
            return self
        return replace(self, reachable=False, agent_ops_error=why)

    def down_reason(self, name: str) -> str:
        """Say why the named host cannot be used."""
        why = self.agent_ops_error
        return f"offload host {name!r}{f': {why}' if why else ' is unreachable'}"


def probe_host(host: OffloadHost, ssh: Runner | None = None) -> ProbeResult:
    """Ask for current remote capacity over this machine's existing SSH master."""
    from agent_ops import offload_guard

    runner = make_runner(PEER_SSH, seconds=12.0) if ssh is None else ssh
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
        error = done.stderr.strip() or "ssh failed"
        if done.returncode == 255:
            error = offload_guard.no_master_error(
                host.name, done.stderr, done.returncode
            )
        return ProbeResult(False, 0.0, 0.0, 0, error)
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
    error = raw.get("agent_ops_error")
    if not isinstance(error, str):
        error = "Agent Ops readiness was not reported"
    workers_ok = isinstance(workers, int) and not isinstance(workers, bool)
    count = workers if isinstance(workers, int) and workers_ok else 0
    return ProbeResult(
        True, float(cpu), float(ram), count, "", workers_ok, gpu_pct, error
    )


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
