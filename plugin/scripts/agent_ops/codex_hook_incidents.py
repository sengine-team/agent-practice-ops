"""CLI entry points for monitoring Codex hooks and preparing a resume."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.codex_hook_evidence import read_events, resume_command
from agent_ops.codex_hook_incidents_scan import Scan as Scan
from agent_ops.codex_hook_incidents_scan import scan as scan
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from argparse import ArgumentParser, Namespace


def register(parser: ArgumentParser) -> None:
    """Add watcher and resume options."""
    operation = parser.add_mutually_exclusive_group()
    _ = operation.add_argument(
        "--events", help="attribute failures from app-server JSONL"
    )
    _ = operation.add_argument(
        "--resume-pane", help="prepare a same-transcript resume for an idle pane"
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


def tick(args: Namespace, now: float) -> int:
    """Scan the live panes or prepare an owner-controlled resume from one idle pane."""
    run = make_runner("herdr", seconds=0.75)
    pane: object = args.resume_pane
    path: object = args.events or os.environ.get("AGENT_OPS_CODEX_HOOK_EVENTS")
    try:
        if isinstance(pane, str):
            command = resume_command(run, pane)
            print(f"Exit Codex in {pane}, then run in the same pane:\n{command}")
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
