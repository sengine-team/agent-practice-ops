"""Host-level Herdr, systemd, and WalkyTalky helpers for ``agent_runs.garden``."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_runs.adhoc import extract_blocked_detail
from agent_runs.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_runs.commands import CommandResult

type ExecFn = Callable[[Sequence[str], Path | None], CommandResult]

_EXEC_PATH_RE = re.compile(r"path=([^;\s]+)")
_HOST_REPO = Path("/mnt/work/projects/machine-configuration-omarchy-main")


def _blocked_detail(target: str, run: ExecFn) -> str:
    if not target:
        return ""
    res = run(["herdr", "agent", "read", target, "--lines", "25"], None)
    return extract_blocked_detail(res.stdout) if res.returncode == 0 else ""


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
    items: list[str] = []
    for row in rows:
        if not isinstance(row, JsonObject) or row.get("agent_status") != "blocked":
            continue
        label = (
            row.get("name") or row.get("display_agent") or row.get("agent") or "agent"
        )
        pane = row.get("pane_id") or "?"
        target = str(row.get("name") or (pane if pane != "?" else ""))
        detail = _blocked_detail(target, run)
        suffix = f" — {detail}" if detail else ""
        items.append(f"herdr: blocked agent {label} ({pane}){suffix}")
    return items


def _git_root_for(raw_path: str) -> Path | None:
    try:
        resolved = Path(raw_path).resolve()
    except OSError:
        return None
    cur = resolved if resolved.is_dir() else resolved.parent
    for parent in (cur, *cur.parents):
        if (parent / ".git").exists():
            return parent
    return None


def _unit_owner_repo(unit: str, run: ExecFn) -> str:
    res = run(
        [
            "systemctl",
            "--user",
            "show",
            "-p",
            "ExecStart,FragmentPath",
            "--value",
            unit,
        ],
        None,
    )
    candidates: list[str] = []
    if res.returncode == 0:
        for line in res.stdout.splitlines():
            match = _EXEC_PATH_RE.search(line)
            if match:
                candidates.append(match.group(1))
            elif line.strip().startswith("/"):
                candidates.append(line.strip())
    for raw in candidates:
        root = _git_root_for(raw)
        if root is not None:
            return str(root)
    return str(_HOST_REPO)


def scan_systemd_failed(run: ExecFn) -> list[str]:
    """Flag failed ``systemd --user`` units with their resolved owning repo."""
    res = run(["systemctl", "--user", "--failed", "--no-legend", "--plain"], None)
    if res.returncode != 0:
        return []
    items: list[str] = []
    for line in res.stdout.splitlines():
        parts = line.split()
        if parts:
            unit = parts[0]
            repo = _unit_owner_repo(unit, run)
            items.append(f"systemd: failed user unit {unit} (repo: {repo})")
    return items


def _oversee_addr(run: ExecFn) -> str:
    who = run(["collie", "walky", "who", "--json"], None)
    if who.returncode != 0:
        return ""
    parsed = loads_object(who.stdout)
    entries = parsed.get("entries") if parsed is not None else None
    if not is_list(entries):
        return ""
    for item in entries:
        if isinstance(item, JsonObject) and item.get("agent_name") in (
            "oversee",
            "oversee-runs",
        ):
            addr = item.get("address")
            if isinstance(addr, str) and addr:
                return addr
    return ""


def notify_oversee(summary: str, run: ExecFn, *, wake: bool = False) -> bool:
    """Send one WalkyTalky alert to ``oversee-runs``, ensuring it is live if ``wake``."""
    addr = _oversee_addr(run)
    if not addr and wake:
        _ = run(["agent-runs", "oversee"], None)
        addr = _oversee_addr(run)
    if not addr:
        return False
    cmd = ["collie", "walky", "send", addr]
    if wake:
        cmd.append("--wake")
    cmd.extend(["--subject", "garden-digest", summary])
    return run(cmd, None).returncode == 0
