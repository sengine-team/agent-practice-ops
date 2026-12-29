"""Local host candidate and in-process CPU/RAM probe."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.commands import PEER_SSH, git_common_dir, make_runner
from agent_ops.offload_probe import PROBE_BODY, ProbeResult, parse_probe
from agent_ops.offload_sync import sync_base

if TYPE_CHECKING:
    from agent_ops.commands import Runner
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


def meminfo_kib(key: str, meminfo: Path = Path("/proc/meminfo")) -> int | None:
    """Return one ``/proc/meminfo`` field such as ``MemAvailable`` in KiB, or None."""
    try:
        text = meminfo.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith(f"{key}:"):
            parts = line.split()
            return int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
    return None


def _ram_gb() -> int | None:
    kib = meminfo_kib("MemTotal")
    return None if kib is None else max(1, kib // (1024 * 1024))


def _has_gpu() -> bool:
    return Path("/dev/nvidia0").exists()


def repo_name(repo: Path) -> str:
    """Return the canonical root directory name of a local Git repository."""
    git = make_runner("git")
    common = git_common_dir(repo, git)
    if common is not None and common.name == ".git" and common.parent.name:
        return common.parent.name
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


_REMOTE_CLAUDE_TRUST = (
    "import json,os,sys,tempfile\n"
    "from pathlib import Path\n"
    "cwd=str(Path(sys.argv[1]).expanduser().resolve())\n"
    "cfg=os.environ.get('CLAUDE_CONFIG_DIR')\n"
    "p=Path(cfg).expanduser()/'.claude.json' if cfg else Path.home()/'.claude.json'\n"
    "if p.is_symlink() and not p.exists(): raise SystemExit(1)\n"
    "t=p.resolve() if p.is_symlink() else p\n"
    "if t.is_dir(): raise SystemExit(1)\n"
    "raw=t.read_text(encoding='utf-8') if t.exists() else ''\n"
    "d=json.loads(raw) if raw.strip() else {}\n"
    "if not isinstance(d,dict): raise SystemExit(1)\n"
    "pr=d.setdefault('projects',{})\n"
    "if not isinstance(pr,dict): raise SystemExit(1)\n"
    "e=pr.setdefault(cwd,{})\n"
    "if not isinstance(e,dict): raise SystemExit(1)\n"
    "if e.get('hasTrustDialogAccepted') is True: raise SystemExit(0)\n"
    "e['hasTrustDialogAccepted']=True; t.parent.mkdir(parents=True,exist_ok=True)\n"
    "fd,tmp=tempfile.mkstemp(dir=t.parent,prefix='.claude.')\n"
    "try:\n"
    " with os.fdopen(fd,'w',encoding='utf-8') as f: f.write(json.dumps(d,indent=2,ensure_ascii=False)+'\\n')\n"
    " Path(tmp).replace(t); print('changed')\n"
    "except BaseException:\n"
    " Path(tmp).unlink(missing_ok=True); raise\n"
)

_REMOTE_CODEX_TRUST = (
    "import json,os,re,sys,tempfile\n"
    "from pathlib import Path\n"
    "cwd=str(Path(sys.argv[1]).expanduser().resolve())\n"
    "cfg=os.environ.get('CODEX_HOME')\n"
    "p=Path(cfg).expanduser()/'config.toml' if cfg else Path.home()/'.codex'/'config.toml'\n"
    "if p.is_symlink() and not p.exists(): raise SystemExit(1)\n"
    "t=p.resolve() if p.is_symlink() else p\n"
    "if t.is_dir(): raise SystemExit(1)\n"
    "old=t.read_text(encoding='utf-8') if t.exists() else ''\n"
    "lines=old.splitlines()\n"
    "hdr=f'[projects.{json.dumps(cwd)}]'\n"
    "sec=re.compile(r'^\\s*\\['); key=re.compile(r'^\\s*trust_level\\s*=')\n"
    "out,i,done=[],0,False\n"
    "while i<len(lines):\n"
    " if lines[i].strip()==hdr:\n"
    "  out.append(lines[i]); i+=1; wrote=False\n"
    "  while i<len(lines) and not sec.match(lines[i]):\n"
    "   if key.match(lines[i]): out.append('trust_level = \"trusted\"'); wrote=True\n"
    "   else: out.append(lines[i])\n"
    "   i+=1\n"
    "  if not wrote: out.append('trust_level = \"trusted\"')\n"
    "  done=True; continue\n"
    " out.append(lines[i]); i+=1\n"
    "if not done:\n"
    " if out and out[-1].strip(): out.append('')\n"
    " out.extend([hdr,'trust_level = \"trusted\"'])\n"
    "new='\\n'.join(out)+'\\n'\n"
    "if new==old: raise SystemExit(0)\n"
    "t.parent.mkdir(parents=True,exist_ok=True)\n"
    "fd,tmp=tempfile.mkstemp(dir=t.parent,prefix='.codex.')\n"
    "try:\n"
    " with os.fdopen(fd,'w',encoding='utf-8') as f: f.write(new)\n"
    " Path(tmp).replace(t); print('changed')\n"
    "except BaseException:\n"
    " Path(tmp).unlink(missing_ok=True); raise\n"
)


def sync_landed(host: OffloadHost, repo: Path, base: str) -> None:
    """Bring the warm clone up to the part of ``base`` that has landed here."""
    git = make_runner("git")
    for branch in ("master", "main"):
        args = ["-C", str(repo), "merge-base", base, f"refs/heads/{branch}"]
        tip = git(args)
        if tip.returncode == 0:
            sync_base(host, (branch, tip.stdout.strip()), repo)
            return


def preapprove_remote_trust(
    host: OffloadHost | None,
    kind: str,
    cwd: Path | str,
    *,
    ssh: Runner | None = None,
) -> bool:
    """Best-effort SSH folder-trust pre-approval on a remote offload host."""
    script = {"claude": _REMOTE_CLAUDE_TRUST, "codex": _REMOTE_CODEX_TRUST}.get(kind)
    if host is None or script is None or not host.ssh_host:
        return False
    runner = make_runner(PEER_SSH, seconds=15.0) if ssh is None else ssh
    cmd = f"python3 -c {shlex.quote(script)} {shlex.quote(str(cwd))}"
    done = runner(("-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host.ssh_host, cmd))
    return done.returncode == 0 and done.stdout.strip() == "changed"


def remote_codex_hook_error(
    host: OffloadHost | None,
    cwd: Path,
    *,
    ssh: Runner | None = None,
) -> str:
    """Reconcile hooks against the Codex installation that will start the pane."""
    if host is None or not host.ssh_host:
        return "Missing SSH host for Codex hook preflight"
    runner = make_runner(PEER_SSH, seconds=45.0) if ssh is None else ssh
    args = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host.ssh_host)
    command = "agent-ops trust-codex-hooks"
    result = runner((*args, f"{command} --launch-dir {shlex.quote(str(cwd))}"))
    if result.returncode == 2 and re.search(
        r"(?m)^agent-ops: error: unrecognized arguments: --launch-dir(?:\s|$)",
        result.stderr,
    ):
        result = runner((*args, command))
    if result.returncode == 0:
        return ""
    detail = (
        result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
    )
    return f"Codex hook preflight failed on {host.name}: {detail}"
