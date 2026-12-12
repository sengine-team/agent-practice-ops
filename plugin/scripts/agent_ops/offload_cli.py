"""CLI for ``agent-ops offload`` list, status, enable, disable, cleanup, and sync."""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

from agent_ops import divisions, offload
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    import argparse


def configure_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops offload`` subcommands."""
    sub = cmd.add_subparsers(dest="offload_command", required=True)
    listing = sub.add_parser("list", help="show configured offload hosts")
    _ = listing.add_argument("--json", action="store_true", dest="json_out")
    _ = listing.add_argument("--probe", action="store_true", help="probe SSH headroom")
    status = sub.add_parser("status", help="show offload hosts with live headroom")
    _ = status.add_argument("--json", action="store_true", dest="json_out")
    for name, help_text in (
        ("enable", "set enabled = true"),
        ("disable", "set enabled = false"),
    ):
        cmd = sub.add_parser(name, help=f"{help_text} for one host")
        _ = cmd.add_argument("name", help="offload host name")
    cleanup = sub.add_parser(
        "cleanup", help="remove clean merged expired remote workspaces"
    )
    _ = cleanup.add_argument("--dry-run", action="store_true")
    _ = cleanup.add_argument("--json", action="store_true", dest="json_out")
    sync = sub.add_parser("sync", help="fast-forward clean warm base clones")
    _ = sync.add_argument("name", nargs="?", default="", help="offload host name")


def cmd_args(args: argparse.Namespace) -> int:
    """Run one ``agent-ops offload`` command."""
    command = str(getattr(args, "offload_command", ""))
    json_out = bool(getattr(args, "json_out", False))
    try:
        if command in {"enable", "disable"}:
            return _toggle(command, str(getattr(args, "name", "")))
        if command == "cleanup":
            return _cleanup(json_out, bool(getattr(args, "dry_run", False)))
        if command == "sync":
            return _sync(str(getattr(args, "name", "")))
        probe = command == "status" or bool(getattr(args, "probe", False))
        return _show(json_out, probe)
    except (OSError, TypeError, ValueError) as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 1


def _denied() -> int | None:
    denied = divisions.require_orchestrator(os.environ)
    if denied is None:
        return None
    _ = sys.stderr.write(f"agent-ops: {denied}\n")
    return 1


def _toggle(command: str, name: str) -> int:
    if (code := _denied()) is not None:
        return code
    offload.set_enabled(name, command == "enable")
    state = "enabled" if command == "enable" else "disabled"
    _ = sys.stdout.write(f"{state} offload host {name}\n")
    return 0


def _sync(name: str) -> int:
    if (code := _denied()) is not None:
        return code
    hosts = offload.load_hosts()
    if name:
        host = next((item for item in hosts if item.name == name), None)
        if host is None or not host.enabled:
            state = "unknown" if host is None else "disabled"
            raise ValueError(f"{state} offload host {name!r}")
        chosen = (host,)
    else:
        chosen = tuple(h for h in hosts if h.enabled and h.keep_warm_repos)
    synced = [offload.sync_warm(host) for host in chosen]
    _ = sys.stdout.write(
        f"synced {len(synced)} warm clone(s)\n"
        + "".join(f"{item}\n" for item in synced)
    )
    return 0


def _cleanup(json_out: bool, dry_run: bool) -> int:
    if (code := _denied()) is not None:
        return code
    removed: list[str] = []
    for host in offload.load_hosts():
        removed.extend(offload.cleanup_workspaces(host, dry_run=dry_run))
    if json_out:
        _ = sys.stdout.write(json.dumps({"removed": removed}) + "\n")
        return 0
    verb = "would remove" if dry_run else "removed"
    _ = sys.stdout.write(f"{verb} {len(removed)} workspace(s)\n")
    if dry_run:
        for path in removed:
            _ = sys.stdout.write(f"{path}\n")
    return 0


def _show(json_out: bool, probe: bool) -> int:
    hosts = offload.load_hosts()
    rows = [
        offload.host_view(host, offload.probe_host(host) if probe else None)
        for host in hosts
    ]
    if json_out:
        _ = sys.stdout.write(json.dumps({"hosts": rows}, indent=2) + "\n")
        return 0
    if not rows:
        _ = sys.stdout.write("no offload hosts configured\n")
        return 0
    for row in rows:
        _ = sys.stdout.write(_line(row) + "\n")
    return 0


def _line(row: dict[str, object]) -> str:
    state = "enabled" if row["enabled"] is True else "disabled"
    classes = row["workload_classes"]
    joined = (
        ",".join(i for i in classes if isinstance(i, str)) if is_list(classes) else ""
    )
    gpu = f" gpu<={row['max_gpu_pct']}%" if row.get("max_gpu_pct") is not None else ""
    live = (
        f" reachable={row['reachable']} cpu={row['cpu_pct']}% ram={row['ram_pct']}%"
        if "reachable" in row
        else ""
    )
    return (
        f"{row['name']} {state} classes={joined} "
        f"cpu<={row['max_cpu_pct']}% ram<={row['max_ram_pct']}%{gpu}{live}"
    )
