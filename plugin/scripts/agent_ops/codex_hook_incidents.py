"""CLI entry points for monitoring Codex hooks and preparing a resume."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.codex_hook_evidence import read_events, session_id
from agent_ops.codex_hook_incidents_scan import Scan as Scan
from agent_ops.codex_hook_incidents_scan import scan as scan
from agent_ops.codex_hook_screen import process_info
from agent_ops.commands import make_runner
from agent_ops.decision_dialog import field
from agent_ops.decision_scan import rows_for

if TYPE_CHECKING:
    from argparse import ArgumentParser, Namespace

    from agent_ops.commands import Runner


from agent_ops.codex_resume import launch_flags as _launch_flags
from agent_ops.codex_resume import read_pane as _pane
from agent_ops.codex_resume import resume_command as resume_command


def register(parser: ArgumentParser) -> None:
    """Add watcher and resume options."""
    operation = parser.add_mutually_exclusive_group()
    _ = operation.add_argument(
        "--restart-inventory",
        action="store_true",
        help="print a pre-restart host inventory as JSON",
    )
    _ = operation.add_argument(
        "--verify-restarts",
        nargs=2,
        metavar=("INVENTORY", "EVENTS"),
        help="check resumed threads against fresh panes and installed hook events",
    )
    _ = operation.add_argument(
        "--events", help="attribute failures from app-server JSONL"
    )
    _ = operation.add_argument(
        "--check-resume",
        nargs=4,
        metavar=("WORKSPACE", "TAB", "PANE", "SESSION"),
        help="validate this fresh shell immediately before a Codex resume",
    )
    _ = operation.add_argument(
        "--resume-pane", help="prepare an idle Codex session's resume in a fresh pane"
    )


def _installed_generation() -> str:
    bin_dir = Path(os.environ.get("AGENT_RUNS_BIN_DIR") or Path.home() / ".local/bin")
    target = (bin_dir / "agent-ops").resolve()
    if len(target.parts) < 5:
        return ""
    project, revision, plugin, scripts, name = target.parts[-5:]
    if (project, plugin, scripts, name) == (
        "agent-practice-ops",
        "plugin",
        "scripts",
        "agent-ops",
    ):
        return revision if re.fullmatch(r"[a-f0-9]{40,64}", revision) else ""
    return ""


def check_resume(
    run: Runner, workspace: str, old_tab: str, old_pane: str, session: str
) -> None:
    """Bind the check to this shell, never to an unrelated focused pane."""
    pane = os.environ.get("HERDR_PANE_ID", "")
    tab = os.environ.get("HERDR_TAB_ID", "")
    if (
        not pane
        or not tab
        or pane == old_pane
        or tab == old_tab
        or os.environ.get("HERDR_WORKSPACE_ID") != workspace
    ):
        raise ValueError("resume requires a fresh pane and tab in the source workspace")
    for pid, tid in ((old_pane, old_tab), (pane, tab)):
        row = _pane(run, pid)
        if (field(row, "workspace_id"), field(row, "tab_id")) != (workspace, tid):
            raise ValueError("Herdr workspace, tab or pane identity changed")
    agents = rows_for(run, "agent")
    if agents is None or any(
        a.get("pane_id") in {pane, old_pane} or session_id(a) == session for a in agents
    ):
        raise ValueError("existing session or pane binding needs reconciliation")
    info = process_info(run, pane)
    if info.get("pane_id") != pane or info.get("shell_pid") != os.getppid():
        raise ValueError("Herdr shell PID does not match this launch")


def tick(args: Namespace, now: float) -> int:
    """Scan the live panes or prepare an owner-controlled resume from one idle pane."""
    run = make_runner("herdr", seconds=0.75)
    pane: object = args.resume_pane
    path: object = args.events or os.environ.get("AGENT_OPS_CODEX_HOOK_EVENTS")
    try:
        verification = getattr(args, "verify_restarts", None)
        if verification or getattr(args, "restart_inventory", False):
            from agent_ops import codex_restart

            current = codex_restart.inventory(run, now, resume_command, _launch_flags)
            if not verification:
                print(json.dumps(current))
                return 0
            from agent_ops.codex_bundle_files import build

            generation = _installed_generation()
            if not generation:
                raise ValueError("No installed Agent Ops revision")
            directory = Path(
                os.environ.get("AGENT_RUNS_BIN_DIR") or Path.home() / ".local/bin"
            )
            snapshot = (directory / "agent-ops").resolve(strict=True).parents[2]
            if snapshot.name != generation:
                raise ValueError("Installed revision changed during inventory")
            with TemporaryDirectory() as scratch:
                bundle = build(snapshot, Path(scratch))
            report = codex_restart.verify(
                Path(verification[0]),
                Path(verification[1]),
                current,
                generation,
                bundle,
            )
            print(json.dumps(report))
            return int(report.get("checks") != {"codex_restarted": True})
        if check := getattr(args, "check_resume", None):
            check_resume(run, *check)
            return 0
        if isinstance(pane, str):
            command = resume_command(run, pane)
            print(
                f"At a clean checkpoint, exit Codex gracefully in {pane} and verify "
                "the old process has stopped before resuming the thread.\n"
                "Keep the old pane and tab. Open a fresh shell in a new pane in its "
                "own new tab in the same workspace. Run as the original account:\n"
                f"{command}"
            )
            return 0
        events = read_events(Path(path)) if isinstance(path, str) else None
    except (OSError, ValueError) as exc:
        print(str(exc))
        return 1
    return int(
        not scan(
            run,
            divisions.load_divisions(),
            divisions.state_path(),
            Scan(_installed_generation(), events),
            now=now,
        )
    )
