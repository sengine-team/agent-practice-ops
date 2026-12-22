"""Shared Git and fake Herdr fixtures for dispatch worker and tick tests."""

from __future__ import annotations

import json
import os
import subprocess
from typing import TYPE_CHECKING

from agent_ops import units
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


def init_plan(
    repo: Path,
    rows: Sequence[str],
    *,
    run_id: str = "",
    cols: str = "",
    policy: str = "",
    now: float = 100.0,
    commit: bool = False,
) -> Path:
    head = f"id | title | modules | depends_on | skeleton | check{cols}"
    sep = " | ".join(["---"] * len(head.split("|")))
    pol = f"## Run policy\n\n{policy}\n\n" if policy else ""
    body = f"# Plan\n\n{pol}## Units\n\n| {head} |\n| {sep} |\n"
    plan = repo / "plan.md"
    plan.write_text(body + "".join(f"| {r} |\n" for r in rows))
    if commit:
        git(repo, "add", "plan.md")
        git(repo, "commit", "-m", "add plan")
    if run_id:
        _ = units.init_units(plan, run_id, now=now)
    return plan


def git_runner(argv: Sequence[str]) -> CommandResult:
    done = subprocess.run(["git", *argv], check=False, capture_output=True, text=True)
    return CommandResult(done.returncode, done.stdout, done.stderr)


def claude_screen(prompt: str) -> CommandResult:
    turn = f"\u276f {prompt}\n" if prompt else ""
    return CommandResult(0, f"{turn}──────\n\u276f\n──────", "")


def fake_herdr(calls: list[list[str]], *, holder_status: str = "") -> Runner:
    holder = {"agent_session": {"value": "worker"}, "agent_status": holder_status}

    def _pane(pid: str) -> dict[str, object]:
        return {"pane_id": pid, "workspace_id": "w1", "focused": False}

    responses: dict[str, dict[str, object]] = {
        "agent list": {
            "type": "agent_list",
            "agents": [holder] if holder_status else [],
        },
        "pane process-info": {
            "process_info": {
                "pane_id": "w1:p1",
                "foreground_process_group_id": os.getpgrp(),
            }
        },
        "pane list": {"type": "pane_list", "panes": []},
        "workspace list": {"type": "workspace_list", "workspaces": []},
        "workspace create": {
            "type": "workspace_created",
            "workspace": {"workspace_id": "w1", "label": "x"},
            "tab": {"tab_id": "w1:t1", "workspace_id": "w1"},
            "root_pane": _pane("w1:p1"),
        },
        "tab create": {
            "type": "tab_created",
            "tab": {"tab_id": "w1:t2", "workspace_id": "w1"},
            "root_pane": _pane("w1:p2"),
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
            hist = next(
                (c[3] for c in reversed(calls) if c[:2] == ["agent", "prompt"]), ""
            )
            start = next(
                (c for c in reversed(calls) if c[:2] == ["agent", "start"]), []
            )
            if "grok" not in start:
                return claude_screen(hist)
            return CommandResult(0, f"{hist}\n╭───╮\n│ \u276f │\n╰───╯", "")
        payload = responses.get(" ".join(args[:2]), {})
        return CommandResult(0, json.dumps({"id": "cli:x", "result": payload}), "")

    return run
