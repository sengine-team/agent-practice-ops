"""A listed repository with a checker, for the reviewed hook change tests."""

from __future__ import annotations

import json
import os
import pwd
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import (
    briefs,
    divisions,
    hook_change,
    hook_change_judge,
    hook_change_review,
)
from agent_ops import (
    hook_change_files as files,
)
from agent_ops.commands import CommandResult, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest
    from agent_ops.commands import Runner

GIT = make_runner("git")
AUTHOR, REVIEWER = "d-20260101-0000-aaaa", "d-20260101-0000-bbbb"
CHECK = "MODE = 1\n"
PROFILE = (
    'base = "master"\nmode = "enforce"\n[inner]\npython = "typecheck"\npaths = ["src/"]\n'
    'timeout_seconds = 60\n[deny]\noutside_venv = true\nhook_paths = ["agent_verify/", '
    '"agent-verify.toml", ".claude/settings.json", ".codex/hooks.json"]\n'
)


def settings(path: str, extra: dict[str, object] | None = None) -> str:
    events = ("PreToolUse", "Stop", "SubagentStop")
    hooks = {e: [files.required_group(path, e, "master")] for e in events}
    return json.dumps(
        {"permissions": {"allow": ["Read"]}, "hooks": hooks, **(extra or {})}
    )


def allow_list() -> Path:
    """Where the account's list is, whatever HOME and XDG_CONFIG_HOME say."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".config/agent-ops/hook-change.toml"


def herdr_with_caller_in(*panes: str) -> Runner:
    """Herdr that reports this test process as running inside ``panes``."""

    def run(args: Sequence[str]) -> CommandResult:
        inside = list(args[:2]) == ["pane", "process-info"] and args[-1] in panes
        shell = os.getppid() if inside else 2**30
        info = {"pane_id": args[-1], "shell_pid": shell}
        return CommandResult(0, json.dumps({"result": {"process_info": info}}), "")

    return run


class Repo(NamedTuple):
    path: Path
    state: Path

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(self.path), *args],
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()

    def commit(self, changes: dict[str, str]) -> str:
        for name, text in changes.items():
            (self.path / name).parent.mkdir(parents=True, exist_ok=True)
            _ = (self.path / name).write_text(text, encoding="utf-8")
        _ = self.git("add", "-A")
        _ = self.git("commit", "-qm", "change")
        return self.git("rev-parse", "HEAD")

    def branch(self, changes: dict[str, str]) -> hook_change_judge.Change:
        _ = self.git("checkout", "-qB", "work", "master")
        tip = self.commit(changes)
        _ = self.git("checkout", "-q", "master")
        return hook_change_judge.change_for(
            GIT, (AUTHOR, str(self.path)), ("master", tip)
        )

    def launch(self, dispatch: str, mode: str, pane: str, task: str = "") -> None:
        folder = self.state / "dispatches"
        folder.mkdir(parents=True, exist_ok=True)
        row = {
            "dispatch_id": dispatch,
            "repo": str(self.path),
            "mode": mode,
            "pane": pane,
            "task": task,
        }
        _ = (folder / f"{dispatch}.json").write_text(json.dumps(row), encoding="utf-8")

    def allow(self, *repos: Path) -> None:
        path = allow_list()
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text(
            f"repos = {json.dumps([str(r) for r in repos])}\n", encoding="utf-8"
        )

    def merge_refusal(
        self, change: hook_change_judge.Change, *, use: bool = False
    ) -> str:
        where = (change.dispatch, change.repo)
        return hook_change.merge_refusal(
            GIT, where, ("master", change.tip), self.state, use=use
        )

    def judge(self, change: hook_change_judge.Change) -> list[str]:
        return hook_change_judge.judge(GIT, change, change.base)


def make_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    home = SimpleNamespace(pw_dir=str(tmp_path / "home"))
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: home)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for key in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{key}_NAME", "t")
        monkeypatch.setenv(f"{key}_EMAIL", "t@invalid")
    root = tmp_path / "project"
    root.mkdir()
    made = Repo(root, divisions.state_path())
    _ = made.git("init", "-qb", "master")
    _ = made.commit(
        {
            files.CHECKER: CHECK,
            files.PROFILE: PROFILE,
            files.CLAUDE: settings(files.CLAUDE),
            files.CODEX: settings(files.CODEX),
        }
    )
    conf = divisions.config_path()
    conf.parent.mkdir(parents=True, exist_ok=True)
    _ = conf.write_text(
        f'[divisions.practice]\nshort = "pr"\nrepos = ["{root}"]\n', encoding="utf-8"
    )
    made.allow(root)
    made.launch(AUTHOR, "build", "p-author")
    made.launch(REVIEWER, "review", "p-review")
    return made


def task_for(change: hook_change_judge.Change) -> str:
    return f"Review the hook change. hook-change-review:{change.tip}"


def file_briefs(
    repo: Repo,
    change: hook_change_judge.Change,
    weakens: list[str],
    *,
    decided_by: str = "",
    verdict: str = "approve",
    reviewer: str = REVIEWER,
    filed_by: str | None = None,
) -> tuple[str, str]:
    where = str(repo.path)
    decision = briefs.BriefInput(
        "practice",
        "Grant",
        "\n".join([change.grant_line, *weakens]),
        "decision",
        repo=where,
        run_id=decided_by,
    )
    line = f"hook-change-review: {verdict} {change.tip}"
    expert = briefs.BriefInput(
        "practice",
        "Review",
        "\n".join([line, *weakens]),
        "info",
        repo=where,
        run_id=reviewer,
        filed_by=reviewer if filed_by is None else filed_by,
    )
    return briefs.add_brief(decision).id, briefs.add_brief(expert).id


def grant(
    repo: Repo, change: hook_change_judge.Change, *, lead: str = "p-lead"
) -> None:
    weakens = hook_change_judge.judge(GIT, change, change.base)
    repo.launch(REVIEWER, "review", "p-review", task_for(change))
    pair = file_briefs(repo, change, weakens)
    _ = hook_change_review.check_review(
        change, "practice", pair, weakens=weakens, state=repo.state
    )
    row: dict[str, object] = {
        "repo": change.repo,
        "dispatch": change.dispatch,
        "base": change.base,
        "tip": change.tip,
        "decision": pair[0],
        "expert": pair[1],
        "lead_pane": lead,
        "weakens": weakens,
    }
    hook_change.record(row, change, repo.state)
