"""Host-level Herdr and systemd helpers for ``agent_ops.garden``."""

from __future__ import annotations

import os
import re
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.adhoc import extract_blocked_detail
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.wake import WakeOptions, wake_agent

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops.commands import CommandResult

type ExecFn = Callable[[Sequence[str], Path | None], CommandResult]

_EXEC_PATH_RE = re.compile(r"path=([^;\s]+)")
_HOST_PROVIDERS_REL = Path("agent-practices/host-providers")


def _blocked_detail(target: str, run: ExecFn) -> str:
    if not target:
        return ""
    res = run(["herdr", "agent", "read", target, "--lines", "25"], None)
    return extract_blocked_detail(res.stdout) if res.returncode == 0 else ""


def _blocked_row_finding(row: object, run: ExecFn) -> str | None:
    if not isinstance(row, JsonObject) or row.get("agent_status") != "blocked":
        return None
    label = row.get("name") or row.get("display_agent") or row.get("agent") or "agent"
    pane = row.get("pane_id") or "?"
    target = str(row.get("name") or (pane if pane != "?" else ""))
    detail = _blocked_detail(target, run)
    suffix = f" — {detail}" if detail else ""
    role = "leader" if target == "oversee" or target.startswith("ovr-") else "agent"
    return f"herdr: blocked {role} {label} ({pane}){suffix}"


def scan_herdr_agents(run: ExecFn) -> list[str]:
    """Flag live Herdr agents stuck in ``blocked`` status."""
    res = run(["herdr", "agent", "list"], None)
    if res.returncode != 0:
        return []
    parsed = loads_object(res.stdout)
    result = parsed.get("result") if parsed is not None else None
    rows = result.get("agents") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return []
    return [f for row in rows if (f := _blocked_row_finding(row, run)) is not None]


def _host_provider_repo(resolved: Path, host_repo: Path) -> Path | None:
    home_root = Path.home() / ".local/share" / _HOST_PROVIDERS_REL
    xdg = os.environ.get("XDG_DATA_HOME")
    roots = [Path(xdg) / _HOST_PROVIDERS_REL, home_root] if xdg else [home_root]
    for base in roots:
        try:
            rel = resolved.relative_to(base.resolve())
        except (OSError, ValueError):
            continue
        if len(rel.parts) >= 3 and not any(p.startswith(".") for p in rel.parts[:2]):
            return host_repo.parent / rel.parts[0]
    return None


def _repo_for_path(raw_path: str, host_repo: Path | None) -> Path | None:
    try:
        resolved = Path(raw_path).resolve()
    except OSError:
        return None
    if host_repo is not None and (provider := _host_provider_repo(resolved, host_repo)):
        return provider
    cur = resolved if resolved.is_dir() else resolved.parent
    for parent in (cur, *cur.parents):
        if (parent / ".git").exists():
            return parent
    return None


def _unit_owner_repo(unit: str, run: ExecFn, host_repo: Path | None) -> str:
    props = "ExecStart,FragmentPath"
    res = run(["systemctl", "--user", "show", "-p", props, "--value", unit], None)
    candidates: list[str] = []
    if res.returncode == 0:
        for line in res.stdout.splitlines():
            match = _EXEC_PATH_RE.search(line)
            if match:
                candidates.append(match.group(1))
            elif line.strip().startswith("/"):
                candidates.append(line.strip())
    for raw in candidates:
        if (root := _repo_for_path(raw, host_repo)) is not None:
            return str(root)
    return str(host_repo) if host_repo else "unknown"


def scan_systemd_failed(run: ExecFn) -> list[str]:
    """Flag failed ``systemd --user`` units with their resolved owning repo."""
    res = run(["systemctl", "--user", "--failed", "--no-legend", "--plain"], None)
    if res.returncode != 0:
        return []
    configured = os.environ.get("AGENT_OPS_HOST_REPO")
    host_repo = Path(configured).expanduser() if configured else None
    items: list[str] = []
    for line in res.stdout.splitlines():
        parts = line.split()
        if parts:
            unit = parts[0]
            repo = _unit_owner_repo(unit, run, host_repo)
            items.append(f"systemd: failed user unit {unit} (repo: {repo})")
    return items


def notify_oversee(summary: str, run: ExecFn, *, wake: bool = False) -> bool:
    """Queue a General Staff digest notice and report durable acceptance."""
    res = wake_agent(
        "oversee",
        summary,
        opts=WakeOptions(key=f"garden:{sha256(summary.encode()).hexdigest()[:16]}"),
    )
    return res.outcome == "queued"
