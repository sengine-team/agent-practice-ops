"""Host-level Herdr and systemd helpers for ``agent_ops.garden``."""

from __future__ import annotations

import os
import re
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.adhoc import extract_blocked_detail
from agent_ops.commands import CommandResult
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.wake import WakeOptions, mark_oversee_owed, wake_agent

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

type ExecFn = Callable[[Sequence[str], Path | None], CommandResult]

_EXEC_PATH_RE = re.compile(r"path=([^;\s]+)")
_WATCH_WS_RE = re.compile(r"oversee|chat|.+:ovr")
_LEADER_RE = re.compile(r"^(?:oversee$|ovr-)")
_PROVIDERS_REL = Path("agent-practices/host-providers")
_SHOW_UNIT = ("systemctl", "--user", "show", "-p", "ExecStart,FragmentPath", "--value")


def _blocked_row_finding(row: JsonObject, run: ExecFn) -> str | None:
    if row.get("agent_status") != "blocked":
        return None
    name, pane = str(row.get("name") or ""), str(row.get("pane_id") or "?")
    cands = (name, row.get("display_agent"), row.get("agent"))
    label, target = next(filter(None, cands), "agent"), name or pane.strip("?")
    cmd = ["herdr", "agent", "read", target, "--lines", "25"]
    res = run(cmd, None) if target else CommandResult(1)
    detail = extract_blocked_detail(res.stdout) if res.returncode == 0 else ""
    role = ("agent", "leader")[bool(_LEADER_RE.match(target))]
    return f"herdr: blocked {role} {label} ({pane})" + (f" — {detail}" * bool(detail))


def _herdr_list(run: ExecFn, noun: str, key: str) -> list[JsonObject]:
    res = run(["herdr", noun, "list"], None)
    if res.returncode != 0 or not (parsed := loads_object(res.stdout)):
        return []
    result = parsed.get("result")
    rows = result.get(key) if isinstance(result, JsonObject) else None
    return [r for r in rows if isinstance(r, JsonObject)] if is_list(rows) else []


def scan_herdr_agents(run: ExecFn) -> list[str]:
    """Flag live Herdr agents stuck in ``blocked`` status."""
    rows = _herdr_list(run, "agent", "agents")
    return list(filter(None, (_blocked_row_finding(r, run) for r in rows)))


def _pane_drop(pane: JsonObject, ws_map: dict[str, str]) -> str | None:
    ws = ws_map.get(str(pane.get("workspace_id", "")), "")
    agent = str(pane.get("agent") or "").strip()
    st, pid = str(pane.get("agent_status", "")).lower(), str(pane.get("pane_id", "?"))
    label = str(pane.get("label") or pid)
    if not _WATCH_WS_RE.fullmatch(ws) or label == f"{ws}-sleeping":
        return None
    if (bool(agent), st == "unknown") == (True, False):
        return None
    why = ("no agent", "status unknown")[bool(agent)]
    return f"herdr: pane drop in {ws} {label} ({pid}) — {why}"


def scan_herdr_panes(run: ExecFn) -> list[str]:
    """Flag dropped desk/chat panes and agy panes without agent_session."""
    panes = _herdr_list(run, "pane", "panes")
    ws_list = _herdr_list(run, "workspace", "workspaces")
    ws_map = {str(w.get("workspace_id", "")): str(w.get("label", "")) for w in ws_list}
    out = list(filter(None, (_pane_drop(p, ws_map) for p in panes)))
    states = [(p.get("agent"), bool(p.get("agent_session"))) for p in panes]
    n = states.count(("agy", False))
    return [*out, *([f"herdr: agy panes missing agent_session x{n}"] * bool(n))]


def _host_provider_repo(resolved: Path, host_repo: Path) -> Path | None:
    xdg = os.environ.get("XDG_DATA_HOME", "")
    bases = [Path(xdg) / _PROVIDERS_REL] * bool(xdg)
    bases.append(Path.home() / ".local/share" / _PROVIDERS_REL)
    for base in bases:
        try:
            b = base.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(b):
            continue
        rel = resolved.relative_to(b).parts
        if all((len(rel) >= 3, "." not in (rel[0][:1], rel[1][:1]))):
            return host_repo.parent / rel[0]
    return None


def _repo_for_path(raw_path: str, host_repo: Path | None) -> Path | None:
    try:
        resolved = Path(raw_path).resolve()
    except OSError:
        return None
    provider = _host_provider_repo(resolved, host_repo) if host_repo else None
    cur = resolved if resolved.is_dir() else resolved.parent
    git_r = next((p for p in (cur, *cur.parents) if (p / ".git").exists()), None)
    return provider or git_r


def _unit_owner_repo(unit: str, run: ExecFn, host_repo: Path | None) -> str:
    res = run([*_SHOW_UNIT, unit], None)
    for ln in res.stdout.splitlines() * (res.returncode == 0):
        raw = m.group(1) if (m := _EXEC_PATH_RE.search(ln)) else ln.strip()
        if raw.startswith("/") and (root := _repo_for_path(raw, host_repo)):
            return str(root)
    return str(host_repo or "unknown")


def scan_systemd_failed(run: ExecFn) -> list[str]:
    """Flag failed ``systemd --user`` units with their resolved owning repo."""
    res = run(["systemctl", "--user", "--failed", "--no-legend", "--plain"], None)
    cfg = os.environ.get("AGENT_OPS_HOST_REPO")
    host = Path(cfg).expanduser() if cfg else None
    lines = res.stdout.splitlines() * (res.returncode == 0)
    units, owner = [ln.split()[0] for ln in lines if ln.strip()], _unit_owner_repo
    return [
        f"systemd: failed user unit {u} (repo: {owner(u, run, host)})" for u in units
    ]


def notify_oversee(summary: str, run: ExecFn, *, wake: bool = False) -> bool:
    """Queue a General Staff digest notice and mark Oversee owed when waking."""
    del run
    opts = WakeOptions(key=f"garden:{sha256(summary.encode()).hexdigest()[:16]}")
    queued = wake_agent("oversee", summary, opts=opts).outcome == "queued"
    _ = mark_oversee_owed(queued=queued, wake=wake)
    return queued
