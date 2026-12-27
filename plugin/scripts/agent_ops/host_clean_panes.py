"""Closing agentless Herdr panes left in removable or deleted workspaces."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import interactive_store
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from agent_ops.host_clean_config import (
        HostCleanConfig,
        HostCleanReport,
        HostCleanRunners,
    )

_DEAD_STATUSES = frozenset({"", "unknown", "exited", "stopped"})


def _workspace_of(cwd: Path, roots: tuple[Path, ...]) -> Path | None:
    for root in (r for r in roots if cwd.is_relative_to(r)):
        parts = cwd.relative_to(root).parts
        if parts and parts[0].startswith("dispatch-"):
            return root / parts[0]
    return None


def agentless(row: JsonObject) -> bool:
    status = str(row.get("agent_status") or "")
    return row.get("focused") is not True and status in _DEAD_STATUSES


def _occupied_panes(run: HostCleanRunners) -> frozenset[str] | None:
    result = run.herdr(["agent", "list"])
    body = loads_object(result.stdout) if result.returncode == 0 else None
    payload = body.get("result") if body is not None else None
    rows = payload.get("agents") if isinstance(payload, JsonObject) else None
    if not is_list(rows):
        return None
    occupied: set[str] = set()
    for row in rows:
        pid = row.get("pane_id") if isinstance(row, JsonObject) else None
        if not isinstance(pid, str) or not pid:
            return None
        occupied.add(pid)
    return frozenset(occupied)


def _idle_shell(run: HostCleanRunners, pane: str) -> bool:
    done = run.herdr(["pane", "process-info", "--pane", pane])
    row = loads_object(done.stdout) if done.returncode == 0 else None
    payload = row.get("result") if row is not None else None
    info = payload.get("process_info") if isinstance(payload, JsonObject) else None
    if not isinstance(info, JsonObject):
        return False
    processes, shell = info.get("foreground_processes"), info.get("shell_pid")
    return is_list(processes) and all(
        isinstance(process, JsonObject)
        and isinstance(pid := process.get("pid"), int)
        and pid == shell
        for process in processes
    )


def _dead_pane_ids(
    run: HostCleanRunners, cfg: HostCleanConfig, ready: set[Path]
) -> list[tuple[str, str]]:
    rows = interactive_store.herdr_rows(run.herdr, ["pane", "list"], "panes")
    if not rows or (occupied := _occupied_panes(run)) is None:
        return []
    found: list[tuple[str, str]] = []
    for row in (r for r in rows if agentless(r)):
        pid, cwd = str(row.get("pane_id") or ""), str(row.get("cwd") or "")
        ws = _workspace_of(Path(cwd), cfg.workspace_roots) if pid and cwd else None
        if (
            ws is not None
            and pid not in occupied
            and (ws in ready or not ws.exists())
            and _idle_shell(run, pid)
        ):
            found.append((pid, cwd))
    return found


def close_panes(
    run: HostCleanRunners, cfg: HostCleanConfig, ready: set[Path], rep: HostCleanReport
) -> None:
    for pid, cwd in _dead_pane_ids(run, cfg, ready):
        if not rep.dry_run:
            done = run.herdr(["pane", "close", pid])
            if done.returncode != 0:
                rep.errors.append(
                    f"pane {pid}: {done.stderr.strip() or 'close failed'}"
                )
                continue
        rep.panes.append(f"{pid} ({cwd})")
