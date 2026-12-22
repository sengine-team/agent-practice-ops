"""Tests for `plan verify --live --mark`, the hand-edit lint and status helpers."""

from __future__ import annotations

import argparse
import stat
import subprocess
from typing import TYPE_CHECKING

import pytest
from agent_ops import verification_cli
from agent_ops.verification_links import LinkDraft, add_links
from agent_ops.verification_live import verify_live
from agent_ops.verification_mark import mark_plan
from agent_ops.verification_status import (
    lint_status,
    plan_status,
    refusals,
    with_status,
)
from agent_ops.verification_verify import VerifyRequest, contract_of

if TYPE_CHECKING:
    from pathlib import Path

PLAN_PATH = "docs/plans/sample.md"

PLAN = """\
---
kind: plan
status: draft
---

# Sample plan

## Units

| id | title |
| --- | --- |
| 1 | Path |
| 2 | Other path |

## Acceptance contract

```toml
[[unit]]
id = "1"
check = [{ kind = "path", path = "hello.txt" }]

[[unit]]
id = "2"
check = [{ kind = "path", path = "other.txt" }]
```
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def _repo(tmp_path: Path, *, other: bool = True) -> tuple[Path, str]:
    origin = tmp_path / "origin.git"
    _ = subprocess.run(
        ["git", "init", "--bare", "--initial-branch=master", str(origin)],
        check=True,
        capture_output=True,
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    _ = _git(repo, "init", "--initial-branch=master")
    _ = _git(repo, "config", "user.email", "test@example.com")
    _ = _git(repo, "config", "user.name", "Test")
    _ = _git(repo, "remote", "add", "origin", str(origin))
    _ = (repo / "hello.txt").write_text("hi\n", encoding="utf-8")
    if other:
        _ = (repo / "other.txt").write_text("hi\n", encoding="utf-8")
    plan = repo / PLAN_PATH
    plan.parent.mkdir(parents=True)
    _ = plan.write_text(PLAN, encoding="utf-8")
    _ = _git(repo, "add", ".")
    _ = _git(repo, "commit", "-m", "initial")
    _ = _git(repo, "push", "-u", "origin", "master")
    sha = _git(repo, "rev-parse", "HEAD")
    for unit in ("1", "2"):
        _ = add_links(LinkDraft(repo, (sha,), PLAN_PATH, unit, "d-test", "test"))
    return repo, sha


def _live_binary(tmp_path: Path, sha: str) -> Path:
    script = tmp_path / "providers" / sha / "plugin" / "scripts" / "agent-ops"
    script.parent.mkdir(parents=True, exist_ok=True)
    _ = script.write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    link = tmp_path / "bin" / "agent-ops"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(script)
    return link


def _args(repo: Path, **extra: object) -> argparse.Namespace:
    base: dict[str, object] = {
        "plan_command": "verify",
        "plan": str(repo / PLAN_PATH),
        "sha": None,
        "live": True,
        "mark": True,
        "contract": None,
        "repo": str(repo),
        "units": [],
        "check_timeout": 60.0,
        "total_timeout": 120.0,
    }
    base.update(extra)
    return argparse.Namespace(**base)


def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sha: str) -> None:
    monkeypatch.setenv("AGENT_RUNS_BIN_DIR", str(_live_binary(tmp_path, sha).parent))


def test_with_status_changes_only_the_status_line() -> None:
    marked = with_status(PLAN, "implemented")
    assert plan_status(marked) == "implemented"
    assert marked.replace("status: implemented", "status: draft") == PLAN
    assert plan_status("# no frontmatter\n") is None


def test_frontmatter_only_change_keeps_the_contract_hash() -> None:
    assert contract_of(PLAN)[1] == contract_of(with_status(PLAN, "implemented"))[1]


def test_mark_commits_status_on_a_branch_when_every_unit_shipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, sha = _repo(tmp_path)
    _env(tmp_path, monkeypatch, sha)

    assert verification_cli.cmd(_args(repo), repo) == 0

    branch = next(
        line.strip(" *")
        for line in _git(repo, "branch", "--list", "agent-ops/plan-mark-*").splitlines()
    )
    shown = _git(repo, "show", f"{branch}:{PLAN_PATH}")
    assert plan_status(shown) == "implemented"
    assert _git(repo, "rev-parse", f"{branch}~1") == sha
    assert "Receipt: v-" in _git(repo, "log", "-1", "--format=%B", branch)
    assert _git(repo, "diff", "--name-only", sha, branch) == PLAN_PATH
    assert plan_status((repo / PLAN_PATH).read_text(encoding="utf-8")) == "draft"
    assert not _git(repo, "worktree", "list").count("ao-plan-mark-")


def test_mark_refuses_a_unit_that_is_not_shipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, sha = _repo(tmp_path, other=False)
    _env(tmp_path, monkeypatch, sha)

    assert verification_cli.cmd(_args(repo), repo) == 1
    assert "unit 2 is missing" in capsys.readouterr().err
    assert not _git(repo, "branch", "--list", "agent-ops/plan-mark-*")


def test_mark_refuses_a_live_commit_not_on_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _ = _repo(tmp_path)
    _ = (repo / "extra.txt").write_text("local\n", encoding="utf-8")
    _ = _git(repo, "add", "extra.txt")
    _ = _git(repo, "commit", "-m", "unpushed")
    local = _git(repo, "rev-parse", "HEAD")
    for unit in ("1", "2"):
        _ = add_links(LinkDraft(repo, (local,), PLAN_PATH, unit, "d-test", "test"))
    _env(tmp_path, monkeypatch, local)

    assert verification_cli.cmd(_args(repo), repo) == 1
    assert "is not on origin" in capsys.readouterr().err
    assert not _git(repo, "branch", "--list", "agent-ops/plan-mark-*")


def test_mark_refuses_sha_mode_and_unit_limits(tmp_path: Path) -> None:
    repo = tmp_path
    assert verification_cli.cmd(_args(repo, live=False, sha="HEAD"), repo) == 2
    assert verification_cli.cmd(_args(repo, contract="x.md"), repo) == 2
    limited = {"mode": "live", "on_origin": True, "limited_to": ["1"], "units": []}
    assert "the run was limited by --unit" in refusals(limited)
    with pytest.raises(ValueError, match="--unit"):
        _ = mark_plan(limited)


def test_lint_refuses_hand_set_implemented_until_a_marking_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, sha = _repo(tmp_path)
    plan = repo / PLAN_PATH
    assert lint_status(plan) is None
    _ = plan.write_text(with_status(PLAN, "implemented"), encoding="utf-8")
    assert verification_cli.lint(plan) == 2
    assert "--mark" in (lint_status(plan) or "")

    limited = VerifyRequest(repo, plan, "", units=("1",))
    _ = verify_live(limited, live_binary=_live_binary(tmp_path, sha))
    assert lint_status(plan) is not None

    _ = verify_live(
        VerifyRequest(repo, plan, ""), live_binary=tmp_path / "bin" / "agent-ops"
    )
    assert lint_status(plan) is None
    assert verification_cli.lint(plan) == 0

    _ = plan.write_text(
        with_status(PLAN, "implemented").replace("other.txt", "third.txt"),
        encoding="utf-8",
    )
    assert lint_status(plan) is not None


def test_mark_failure_leaves_no_branch_or_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, sha = _repo(tmp_path)
    receipt = verify_live(
        VerifyRequest(repo, repo / PLAN_PATH, ""),
        live_binary=_live_binary(tmp_path, sha),
    )
    bad = {**receipt, "contract_sha256": "0" * 64}
    with pytest.raises(ValueError, match="differs from the receipt"):
        _ = mark_plan(bad)
    assert not _git(repo, "branch", "--list", "agent-ops/plan-mark-*")
    assert len(_git(repo, "worktree", "list").splitlines()) == 1


def test_mark_refuses_a_plan_already_implemented_on_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _ = _repo(tmp_path)
    plan = repo / PLAN_PATH
    _ = plan.write_text(with_status(PLAN, "implemented"), encoding="utf-8")
    _ = _git(repo, "commit", "-qam", "mark")
    _ = _git(repo, "push", "-q", "origin", "master")
    sha = _git(repo, "rev-parse", "HEAD")
    for unit in ("1", "2"):
        _ = add_links(LinkDraft(repo, (sha,), PLAN_PATH, unit, "d-test", "test"))
    receipt = verify_live(
        VerifyRequest(repo, plan, ""), live_binary=_live_binary(tmp_path, sha)
    )
    with pytest.raises(ValueError, match="already implemented"):
        _ = mark_plan(receipt)
    assert not _git(repo, "branch", "--list", "agent-ops/plan-mark-*")


def test_lint_finds_the_receipt_from_a_linked_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, sha = _repo(tmp_path)
    _ = verify_live(
        VerifyRequest(repo, repo / PLAN_PATH, ""),
        live_binary=_live_binary(tmp_path, sha),
    )
    tree = tmp_path / "linked"
    _ = _git(repo, "worktree", "add", "-q", "--detach", str(tree), sha)
    plan = tree / PLAN_PATH
    _ = plan.write_text(with_status(PLAN, "implemented"), encoding="utf-8")
    assert lint_status(plan) is None


def test_on_origin_unknown_refuses_marking() -> None:
    receipt = {
        "mode": "live",
        "on_origin": "unknown",
        "commit": "abc",
        "units": [{"id": "1", "verdict": "shipped"}],
    }
    assert refusals(receipt) == ["live commit abc is not on origin"]
