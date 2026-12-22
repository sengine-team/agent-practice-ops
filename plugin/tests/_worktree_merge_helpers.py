"""Build isolated dispatch worktrees and exercise their merge gates."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    dispatch_worktree,
)
from agent_ops.commands import CommandResult, Runner

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _commit_file(repo: Path, name: str, text: str, msg: str) -> None:
    _ = (repo / name).write_text(text, encoding="utf-8")
    _ = _git(repo, "add", name)
    _ = _git(repo, "commit", "-m", msg)


def _init_repo(repo: Path, branch: str = "main") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ("init", "-b", branch),
        ("config", "user.name", "T"),
        ("config", "user.email", "t@e"),
    ):
        _ = _git(repo, *cmd)
    _commit_file(repo, "app.txt", "line1\nline2\n", "initial")


def _herdr_stub(agents: list[dict[str, object]], calls: list[list[str]] | None = None):
    root = {"result": {"root_pane": {"workspace_id": "w1", "pane_id": "w1:p1"}}}
    replies = {
        ("agent", "list"): json.dumps({"result": {"agents": agents}}),
        ("workspace", "list"): json.dumps({"result": {"workspaces": []}}),
        ("workspace", "create"): json.dumps(root),
    }

    def run(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        if calls is not None:
            calls.append(cmd)
        return CommandResult(0, replies.get(tuple(cmd[:2]), "{}"), "")

    return run


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg = tmp_path / "cfg" / "agent-ops"
    cfg.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    monkeypatch.delenv("AGENT_OPS_STATE_DIR", raising=False)
    toml = '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n'
    _ = (cfg / "config.toml").write_text(toml, encoding="utf-8")
    return tmp_path / "st" / "agent-ops"


def _file_result(
    repo: Path,
    run_id: str,
    severity: briefs.Severity = "info",
    *,
    now: float | None = None,
    division: str = "agent-practice",
    title: str = "gate: pass",
    summary: str = "Test gate finished",
    bind: bool = True,
) -> briefs.Brief:
    text = summary
    if bind:
        try:
            tip = _git(repo, "rev-parse", f"refs/heads/dispatch/{run_id}")
        except subprocess.CalledProcessError:
            tip = ""
        if (
            tip
            and re.search(rf"(?i)commit:\s*{re.escape(tip)}(?![0-9a-f])", text) is None
        ):
            text = f"{text}\ncommit: {tip}"
    return briefs.add_brief(
        briefs.BriefInput(division, title, text, severity, repo.name, run_id),
        now=now,
    )


def _integrate(
    state: Path, herdr: Runner | None = None
) -> list[dispatch_worktree.IntegrateResult]:
    return dispatch_worktree.integrate_completed(
        herdr=_herdr_stub([]) if herdr is None else herdr, state_dir=state
    )


def _blockers(state: Path | None = None) -> list[briefs.Brief]:
    return [
        b
        for b in briefs.list_briefs("agent-practice", state_dir=state)
        if b.severity == "blocker"
    ]


def _feature_worktree(
    repo: Path, state: Path, dispatch_id: str, agent: str, filename: str = "feature.txt"
) -> dispatch_worktree.DispatchWorktree:
    rec = dispatch_worktree.prepare_build_worktree(
        repo, dispatch_id, "agent-practice", agent, state_dir=state
    )
    assert rec is not None
    _commit_file(Path(rec.worktree), filename, "feature\n", "add feature")
    return rec
