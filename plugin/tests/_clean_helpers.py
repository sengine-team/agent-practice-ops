"""Shared Git and Herdr test doubles for ``tests.clean``."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import dispatch_worktree_store
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest

IDLE_FOOTER = (
    "\u276f\n" + "─" * 40 + "\n  ⏵⏵ bypass permissions on · esc to interrupt\n"
)


def git(cwd: Path, *args: str) -> str:
    """Run an isolated git command in ``cwd`` without user hooks or signing."""
    cfg = (
        "user.name=t",
        "user.email=t@example.invalid",
        "commit.gpgsign=false",
        "core.hooksPath=/dev/null",
    )
    cmd = ["git", *(x for c in cfg for x in ("-c", c)), "-C", str(cwd), *args]
    return subprocess.run(
        cmd, capture_output=True, text=True, check=True
    ).stdout.strip()


def pane(
    pid: str, status: str = "done", cwd: object = "", **extra: object
) -> dict[str, object]:
    """An unfocused Herdr pane row in the workspace named by the ``pid`` prefix."""
    ws = pid.split(":")[0]
    row = {"workspace_id": ws, "pane_id": pid, "agent_status": status, "focused": False}
    return row | ({"cwd": str(cwd)} if cwd else {}) | extra


def init_repo(repo: Path, filename: str, branch: str = "main") -> None:
    """Create a real single-commit git repository."""
    repo.mkdir(parents=True)
    _ = git(repo, "init", "-q", "-b", branch)
    _ = (repo / filename).write_text("v1\n", "utf-8")
    _ = (git(repo, "add", filename), git(repo, "commit", "-q", "-m", "init"))


def make_worktree(st_dir: Path, root: Path, did: str, status: str = "active") -> Path:
    """Create a recorded dispatch worktree repo under ``root/.worktrees``."""
    wt = root / ".worktrees" / f"dispatch-{did}"
    init_repo(wt, "README.md")
    rec = dispatch_worktree_store.DispatchWorktree(
        did,
        "agent-practice",
        str(root),
        str(wt),
        f"dispatch/{did}",
        git(wt, "rev-parse", "HEAD"),
        f"ao-{did}",
        1000.0,
        status,
    )
    dispatch_worktree_store.upsert_record(rec, st_dir)
    return wt


@dataclass
class FakeHerdr:
    """In-memory Herdr runner shared by clean tests."""

    panes: list[dict[str, object]]
    agents: list[dict[str, object]] = field(default_factory=list)
    tabs: list[dict[str, object]] = field(default_factory=list)
    visible: dict[str, str] = field(default_factory=dict)
    proc_info: dict[str, dict[str, object]] = field(default_factory=dict)
    prompts: list[tuple[str, str]] = field(default_factory=list)
    fail_prompt: bool = False
    fail_close: set[str] = field(default_factory=set)
    fail_pane_list: bool = False
    closed: list[str] = field(default_factory=list)
    closed_cmds: list[list[str]] = field(default_factory=list)
    workspaces: list[dict[str, object]] = field(
        default_factory=lambda: [{"workspace_id": "wAO", "label": "ap:ao"}]
    )

    def _close(self, args: Sequence[str]) -> CommandResult:
        pid = args[2] if len(args) > 2 else ""
        if pid in self.fail_close:
            return CommandResult(1, "", f"cannot close {pid}")
        self.closed.append(pid)
        self.closed_cmds.append(list(args))
        return CommandResult(0, "{}", "")

    def __call__(self, args: Sequence[str]) -> CommandResult:
        head = tuple(args[:2])
        if head == ("pane", "close"):
            return self._close(args)
        if head == ("pane", "list") and self.fail_pane_list:
            return CommandResult(1, "", "herdr unavailable")
        if head == ("agent", "read"):
            return CommandResult(0, self.visible.get(args[2], IDLE_FOOTER), "")
        if head == ("agent", "prompt"):
            if self.fail_prompt:
                return CommandResult(1, "", "agent_not_found")
            self.prompts.append((args[2], args[3]))
            return CommandResult(0, "{}", "")
        if head == ("pane", "process-info") and "--pane" in args:
            info = self.proc_info.get(args[args.index("--pane") + 1])
            body: dict[str, object] = {"process_info": info} if info else {}
        else:
            key = {
                "workspace": "workspaces",
                "pane": "panes",
                "tab": "tabs",
                "agent": "agents",
            }.get(args[0], "")
            body = {key: getattr(self, key)} if head[1:] == ("list",) and key else {}
        return CommandResult(0, json.dumps({"result": body}), "")


def configure_divisions(
    monkeypatch: pytest.MonkeyPatch, home: Path, divs: dict[str, list[Path]]
) -> None:
    """Point XDG_CONFIG_HOME at ``home`` with an Agent Ops division config."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    (home / "agent-ops").mkdir(parents=True, exist_ok=True)
    body = "".join(
        f"[divisions.{name}]\nrepos = {json.dumps([str(r) for r in repos])}\n"
        for name, repos in divs.items()
    )
    _ = (home / "agent-ops" / "config.toml").write_text(body, "utf-8")
