"""CLI entry points for monitoring Codex hooks and preparing a resume."""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.codex_hook_evidence import read_events, session_id
from agent_ops.codex_hook_incidents_scan import Scan as Scan
from agent_ops.codex_hook_incidents_scan import scan as scan
from agent_ops.codex_hook_screen import embedded_argv, empty_composer, process_info
from agent_ops.commands import make_runner
from agent_ops.decision_dialog import field
from agent_ops.decision_scan import rows_for
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from argparse import ArgumentParser, Namespace
    from collections.abc import Iterator

    from agent_ops.commands import Runner


_SESSION = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_SELECTOR_FLAGS = ("--last", "--all", "--include-non-interactive")
_VALUE_FLAGS = frozenset(
    [
        "-a",
        "--ask-for-approval",
        "-c",
        "--config",
        "-C",
        "--cd",
        "-m",
        "--model",
        "-p",
        "--profile",
        "-s",
        "--sandbox",
        "--add-dir",
        "--enable",
        "--disable",
        "--env",
        "--local-provider",
        "--remote",
        "--remote-auth-token-env",
    ]
)
_SWITCHES = frozenset(
    [
        "--approve-for-me",
        "--cloud",
        "--dangerously-bypass-approvals-and-sandbox",
        "--dangerously-bypass-hook-trust",
        "--no-alt-screen",
        "--no-daemon",
        "--oss",
        "--search",
        "--strict-config",
        "--yolo",
    ]
)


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


def _read_option(arg: str, args: Iterator[str]) -> list[str]:
    flag, equals, _ = arg.partition("=")
    if flag in _VALUE_FLAGS and not equals:
        value = next(args, "")
        if not value or value.startswith("-"):
            raise ValueError(f"Codex launch option {flag} has no value")
        return [arg, value]
    if flag in _VALUE_FLAGS or arg in _SWITCHES or arg[:2] in _VALUE_FLAGS:
        return [arg]
    raise ValueError("Recorded Codex launch has an unsupported option")


def _launch_flags(argv: list[str]) -> list[str]:
    """Keep replayable options and replace the original session selector and prompt."""
    flags: list[str] = []
    args = iter(argv[1:])
    for arg in args:
        if arg == "--":
            break
        if arg != "-" and arg.startswith("-") and arg not in _SELECTOR_FLAGS:
            flags.extend(_read_option(arg, args))
    return flags


def resume_command(run: Runner, pane: str) -> str:
    """Prepare a resume command only for a resting pane with an empty composer."""
    row = next(
        (item for item in rows_for(run, "agent") or [] if item.get("pane_id") == pane),
        JsonObject(),
    )
    session, cwd = session_id(row), field(row, "cwd")
    if row.get("agent") != "codex" or row.get("agent_status") not in ("idle", "done"):
        raise ValueError(f"{pane} has no idle Codex session")
    if not _SESSION.fullmatch(session) or not Path(cwd).is_absolute():
        raise ValueError(f"{pane} has no saved Codex transcript and working directory")
    flags = _launch_flags(embedded_argv(process_info(run, pane)))
    if "--no-daemon" not in flags:
        raise ValueError(
            f"{pane} has no foreground Codex process started with --no-daemon"
        )
    screen = run(["pane", "read", pane, "--source", "visible", "--lines", "35"])
    if (
        screen.returncode
        or not empty_composer(screen.stdout)
        or re.search(
            r"esc to interrupt|background terminal|queued (?:messages?|follow-up inputs)|← \d+ agents?",
            screen.stdout,
            re.IGNORECASE,
        )
    ):
        raise ValueError(
            f"{pane} has a draft, active work or an unrecognized Codex screen"
        )
    return f"cd -- {shlex.quote(cwd)} && {shlex.join(['codex', *flags, 'resume', session])}"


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
