"""Shared Git and fake Herdr fixtures for dispatch worker and tick tests."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.commands import Runner


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _ = git(repo, "init", "-b", "main")
    _ = git(repo, "config", "user.email", "test@example.com")
    _ = git(repo, "config", "user.name", "Test")
    _ = (repo / "README.md").write_text("hi\n")
    _ = git(repo, "add", "README.md")
    _ = git(repo, "commit", "-m", "init")
    return repo


def git_runner(argv: Sequence[str]) -> CommandResult:
    done = subprocess.run(["git", *argv], check=False, capture_output=True, text=True)
    return CommandResult(done.returncode, done.stdout, done.stderr)


def claude_screen(prompt: str) -> CommandResult:
    turn = f"\u276f {prompt}\n" if prompt else ""
    return CommandResult(0, f"{turn}──────\n\u276f\n──────", "")


def fake_herdr(calls: list[list[str]], *, holder_status: str = "") -> Runner:
    holder = {"agent_session": {"value": "worker"}, "agent_status": holder_status}
    responses: dict[str, dict[str, object]] = {
        "agent list": {
            "type": "agent_list",
            "agents": [holder] if holder_status else [],
        },
        "pane list": {"type": "pane_list", "panes": []},
        "workspace list": {"type": "workspace_list", "workspaces": []},
        "workspace create": {
            "type": "workspace_created",
            "workspace": {"workspace_id": "w1", "label": "x"},
            "tab": {"tab_id": "w1:t1", "workspace_id": "w1"},
            "root_pane": {
                "pane_id": "w1:p1",
                "workspace_id": "w1",
                "focused": False,
            },
        },
        "tab create": {
            "type": "tab_created",
            "tab": {"tab_id": "w1:t2", "workspace_id": "w1"},
            "root_pane": {
                "pane_id": "w1:p2",
                "workspace_id": "w1",
                "focused": False,
            },
        },
        "agent start": {"type": "agent_started"},
        "agent prompt": {"type": "agent_prompted"},
    }

    def run(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        calls.append(args)
        if args == ["agent", "list"] and holder_status == "unavailable":
            return CommandResult(1, "", "Herdr unavailable")
        if args[:2] == ["agent", "read"]:
            history = next(
                (c[3] for c in reversed(calls) if c[:2] == ["agent", "prompt"]), ""
            )
            start = next(
                (c for c in reversed(calls) if c[:2] == ["agent", "start"]), []
            )
            if "grok" not in start:
                return claude_screen(history)
            return CommandResult(0, f"{history}\n╭───╮\n│ \u276f │\n╰───╯", "")
        payload = responses.get(" ".join(args[:2]), {})
        return CommandResult(0, json.dumps({"id": "cli:x", "result": payload}), "")

    return run
