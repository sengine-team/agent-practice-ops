"""Run the sign-in probe here and on each offload host with a live SSH master."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import offload, offload_guard
from agent_ops.auth_status import probe, probe_cli
from agent_ops.auth_status.adapters import all_providers
from agent_ops.auth_status.model import PROVIDERS, ProviderAuth, State
from agent_ops.commands import PEER_SSH, make_runner
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime

    from agent_ops.commands import Runner
    from agent_ops.offload import OffloadHost

LOCAL = "local"
SSH_SECONDS = 60.0


@dataclass(frozen=True)
class HostAuth:
    """Every provider's state on one host, or why the host was not probed."""

    host: str
    providers: tuple[ProviderAuth, ...]
    note: str = ""


_LOCAL_IMPORTS = re.compile(
    r"^from __future__ import annotations\n|^from agent_ops\.[\w.]+ import \([^)]*\)\n",
    re.MULTILINE,
)


def remote_source() -> str:
    """``probe_cli`` then ``probe`` as one standard-library script."""
    head = Path(probe_cli.__file__).read_text(encoding="utf-8")
    body = Path(probe.__file__).read_text(encoding="utf-8")
    return head + "\n" + _LOCAL_IMPORTS.sub("", body)


def _remote_command() -> str:
    return "python3 -c " + shlex.quote(remote_source())


def _unreached(name: str, state: State, note: str) -> HostAuth:
    cells = tuple(ProviderAuth(p, state, "ssh master") for p in PROVIDERS)
    return HostAuth(name, cells, note)


def _last_object(stdout: str) -> Mapping[str, object] | None:
    for line in reversed(stdout.strip().splitlines()):
        if line.startswith("{"):
            return loads_object(line)
    return None


def probe_remote(
    host: OffloadHost, now: datetime, ssh: Runner | None = None
) -> HostAuth:
    """Probe one host only over an existing master; never open a new connection."""
    if offload_guard.master_error(host.name, host.ssh_host, ssh):
        return _unreached(host.name, State.UNREACHABLE, "no live SSH master")
    runner = make_runner(PEER_SSH, seconds=SSH_SECONDS) if ssh is None else ssh
    args = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host.ssh_host]
    done = runner([*args, _remote_command()])
    fields = _last_object(done.stdout) if done.returncode == 0 else None
    if fields is None:
        return _unreached(host.name, State.UNKNOWN, "probe gave no result")
    return HostAuth(host.name, all_providers(fields, now))


def probe_local(now: datetime, collect: Callable[[], Mapping[str, object]]) -> HostAuth:
    """Probe this machine in process."""
    return HostAuth(LOCAL, all_providers(collect(), now))


def build(
    now: datetime,
    only: str = "",
    hosts: Sequence[OffloadHost] | None = None,
    ssh: Runner | None = None,
) -> tuple[HostAuth, ...]:
    """The matrix for this machine and every configured remote host, or just ``only``."""
    remote = [
        h for h in (offload.load_hosts() if hosts is None else hosts) if not h.local
    ]
    rows: list[HostAuth] = []
    if only in {"", LOCAL}:
        rows.append(probe_local(now, probe.collect))
    rows.extend(probe_remote(h, now, ssh) for h in remote if only in {"", h.name})
    return tuple(rows)
