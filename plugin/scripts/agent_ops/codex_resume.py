"""Codex resume."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.codex_hook_evidence import session_id
from agent_ops.codex_hook_screen import embedded_argv, empty_composer, process_info
from agent_ops.decision_dialog import field
from agent_ops.decision_scan import rows_for
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Iterator

    from agent_ops.commands import Runner


_SESSION = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")

_SELECTOR_FLAGS = ("--last", "--all", "--include-non-interactive")

_MODEL_FLAGS = ("-m", "--model")

_CONFIG_FLAGS = ("-c", "--config")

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


def _explicit_setting(option: list[str]) -> tuple[str, str]:
    flag, _, value = option[0].partition("=")
    if len(option) == 2:
        value = option[1]
    elif flag[:2] in ("-m", "-c"):
        flag, value = option[0][:2], option[0][2:].removeprefix("=")
    if flag in _MODEL_FLAGS:
        return "model", value.strip()
    if flag in _CONFIG_FLAGS:
        key, _, override = value.partition("=")
        return key.strip(), override.strip().strip("\"'").strip()
    return "", ""


def launch_flags(argv: list[str]) -> tuple[list[str], dict[str, str]]:
    """Keep replayable options and identify explicit launch settings."""
    flags: list[str] = []
    settings: dict[str, str] = {}
    args = iter(argv[1:])
    for arg in args:
        if arg == "--":
            break
        if arg != "-" and arg.startswith("-") and arg not in _SELECTOR_FLAGS:
            option = _read_option(arg, args)
            flags.extend(option)
            setting, value = _explicit_setting(option)
            if setting:
                settings[setting] = value
    return flags, settings


def _require_idle_screen(run: Runner, pane: str) -> None:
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
    flags, settings = launch_flags(embedded_argv(process_info(run, pane)))
    if "--no-daemon" not in flags:
        raise ValueError(
            f"{pane} has no foreground Codex process started with --no-daemon"
        )
    _require_idle_screen(run, pane)
    if not settings.get("model") or not settings.get("model_reasoning_effort"):
        raise ValueError(
            f"{pane} has no recorded explicit Codex model and reasoning effort"
        )
    source = read_pane(run, pane)
    workspace, tab = field(source, "workspace_id"), field(source, "tab_id")
    if not workspace or not tab or workspace != field(row, "workspace_id"):
        raise ValueError("source workspace or tab changed")
    check = shlex.join(
        [
            "agent-ops",
            "codex-hook-incidents",
            "--check-resume",
            workspace,
            tab,
            pane,
            session,
        ]
    )
    return f"cd -- {shlex.quote(cwd)} && {check} && {shlex.join(['codex', *flags, 'resume', session])}"


def read_pane(run: Runner, pane: str) -> JsonObject:
    matches = [r for r in rows_for(run, "pane") or [] if r.get("pane_id") == pane]
    if len(matches) != 1:
        raise ValueError("cannot verify unique Herdr pane")
    return matches[0]
