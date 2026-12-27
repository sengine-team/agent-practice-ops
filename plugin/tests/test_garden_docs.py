"""Tests for deterministic doc-drift detection and doc-garden worker dispatch."""

from __future__ import annotations

import argparse
import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    garden_cli,
    garden_docs,
    garden_docs_dispatch,
    garden_escalate,
    garden_host,
    garden_scan,
)
from agent_ops.commands import CommandResult, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _git_commit(
    repo: Path, rel_path: str, content: str, message: str, *, stamp: int | None = None
) -> None:
    git = make_runner("git")
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    _ = target.write_text(content, encoding="utf-8")
    assert git(["-C", str(repo), "add", rel_path]).returncode == 0
    env = (
        {"GIT_AUTHOR_DATE": f"{stamp} +0000", "GIT_COMMITTER_DATE": f"{stamp} +0000"}
        if stamp is not None
        else None
    )
    runner = make_runner("git", env=env)
    res = runner(
        [
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            message,
        ]
    )
    assert res.returncode == 0, res.stderr


def _setup_division(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *repos: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    cfg = tmp_path / "cfg" / "agent-ops" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    repo_list = ", ".join(f'"{r}"' for r in repos)
    _ = cfg.write_text(
        "[divisions.agent-practice]\n"
        'short = "ap"\n'
        f"repos = [{repo_list}]\n"
        'repo_prefixes = ["agent-practice-"]\n',
        encoding="utf-8",
    )


def test_scan_commit_drift_real_git_repo(tmp_path: Path) -> None:
    git = make_runner("git")
    repo = tmp_path / "demo-cli"
    assert git(["init", "-q", str(repo)]).returncode == 0
    _git_commit(repo, "README.md", "# demo\n", "Initial readme")
    assert garden_docs.scan_commit_drift(repo, garden_scan.default_exec) == []

    _git_commit(
        repo,
        "plugin/scripts/demo_pkg/client.py",
        "RETRY = 2\n",
        "fix: internal retry backoff",
    )
    assert garden_docs.scan_commit_drift(repo, garden_scan.default_exec) == []

    _git_commit(
        repo, "plugin/scripts/demo_pkg/app_cli.py", "FLAG = 1\n", "Update cli flag"
    )
    assert garden_docs.scan_commit_drift(repo, garden_scan.default_exec) == [
        "doc-drift (demo-cli): recent feature/CLI/config commits without doc updates x1"
    ]

    _git_commit(repo, "src/engine.py", "VAL = 2\n", "feat: add streaming output")
    _git_commit(repo, "docs/plans/2026-12-15-p.md", "# plan\n", "Add plan")
    _git_commit(repo, "tests/test_engine.py", "def test_ok(): pass\n", "Add tests")
    _git_commit(repo, "agent-practice-sprawl.toml", "[growth]\n", "Bump cap")
    assert garden_docs.scan_commit_drift(repo, garden_scan.default_exec) == [
        "doc-drift (demo-cli): recent feature/CLI/config commits without doc updates x2"
    ]

    _git_commit(repo, "AGENTS.md", "# agents\n", "Update AGENTS.md")
    assert garden_docs.scan_commit_drift(repo, garden_scan.default_exec) == []

    _git_commit(repo, "docs/features/streaming.md", "# streaming\n", "Document feature")
    assert garden_docs.scan_commit_drift(repo, garden_scan.default_exec) == []

    _git_commit(repo, "scripts/install.bash", "echo ok\n", "Adjust installer")
    assert garden_docs.scan_commit_drift(repo, garden_scan.default_exec) == [
        "doc-drift (demo-cli): recent feature/CLI/config commits without doc updates x1"
    ]

    _git_commit(repo, "plugin/skills/demo/SKILL.md", "# skill\n", "Refresh skill")
    assert garden_docs.scan_commit_drift(repo, garden_scan.default_exec) == []


def test_scan_commit_drift_ignores_routine_justfile_and_ci_workflows(
    tmp_path: Path,
) -> None:
    git = make_runner("git")
    repo = tmp_path / "ci-tuning"
    assert git(["init", "-q", str(repo)]).returncode == 0
    _git_commit(repo, "README.md", "# demo\n", "Initial readme")

    _git_commit(
        repo,
        "justfile",
        'sprawl *args:\n    agent-practice-sprawl check "$@"\n',
        "Standardize justfile sprawl recipes and *args parameters",
    )
    _git_commit(
        repo,
        ".github/workflows/ci.yml",
        "on: [workflow_dispatch]\n",
        "ci: run GitHub Actions only on pull requests or by hand",
    )
    _git_commit(
        repo,
        ".github/workflows/release.yaml",
        "on: [workflow_dispatch]\n",
        "add manual release workflow check",
    )
    assert garden_docs.scan_commit_drift(repo, garden_scan.default_exec) == []

    _git_commit(
        repo,
        "config/defaults.toml",
        "timeout = 10\n",
        "Tune default timeout",
    )
    assert garden_docs.scan_commit_drift(repo, garden_scan.default_exec) == [
        "doc-drift (ci-tuning): recent feature/CLI/config commits without doc updates x1"
    ]


def test_scan_commit_drift_window_and_negative_clamp(tmp_path: Path) -> None:
    git = make_runner("git")
    repo = tmp_path / "window-repo"
    assert git(["init", "-q", str(repo)]).returncode == 0
    _git_commit(
        repo, "src/app_cli.py", "X = 1\n", "feat: old flag", stamp=1_700_000_000
    )
    assert (
        garden_docs.scan_commit_drift(
            repo, garden_scan.default_exec, now=1_700_000_000.0 + 10 * 86400
        )
        == []
    )
    assert garden_docs.scan_commit_drift(
        repo, garden_scan.default_exec, now=1_700_000_000.0 + 3600
    ) == [
        "doc-drift (window-repo): recent feature/CLI/config commits without doc updates x1"
    ]

    seen: list[list[str]] = []

    def capture(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        seen.append(list(argv))
        return CommandResult(0, stdout="")

    assert garden_docs.scan_commit_drift(repo, capture, now=100.0) == []
    assert "--since=@0" in seen[0]
    assert "--until=@100" in seen[0]


def test_scan_docs_check_stale_and_failure(tmp_path: Path) -> None:
    repo = tmp_path / "docs-app"
    repo.mkdir()
    assert garden_docs.scan_docs_check(repo, lambda _a, _c: CommandResult(0)) == []

    (repo / "agent-practice-docs.toml").touch()
    fail_res = garden_docs.scan_docs_check(
        repo, lambda _a, _c: CommandResult(1, stderr="dangling link")
    )
    assert fail_res == ["docs-app: agent-practice-docs check failed"]
    assert garden_docs.is_doc_finding(fail_res[0]) is True

    timeout_res = garden_docs.scan_docs_check(
        repo,
        lambda _a, _c: CommandResult(124, stderr="skipped: garden repo budget spent"),
    )
    assert timeout_res == ["docs-app: Docs check unavailable (exit 124)"]
    assert garden_docs.is_doc_finding(timeout_res[0]) is False

    stale_json = json.dumps(
        {
            "summary": {
                "by_type": {
                    "stale": 2,
                    "legacy_unverified": 1,
                    "orphan": 4,
                    "feature_size": 3,
                }
            }
        }
    )
    stale_res = garden_docs.scan_docs_check(
        repo, lambda _a, _c: CommandResult(0, stdout=stale_json)
    )
    assert stale_res == [
        "doc-drift (docs-app): agent-practice-docs flagged stale/drifted docs x3"
    ]

    benign_json = json.dumps({"summary": {"by_type": {"orphan": 4, "feature_size": 2}}})
    assert (
        garden_docs.scan_docs_check(
            repo, lambda _a, _c: CommandResult(0, stdout=benign_json)
        )
        == []
    )


def test_escalation_level3_doc_garden_dispatch_dedup_cap_and_cooldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_a, repo_b = tmp_path / "demo-app", tmp_path / "second-app"
    (repo_a / ".git").mkdir(parents=True)
    (repo_b / ".git").mkdir(parents=True)
    _setup_division(tmp_path, monkeypatch, repo_a, repo_b)

    calls: list[list[str]] = []
    ok = CommandResult(
        0,
        stdout="ignoring stale dispatch d-20261215-1300-dead\ndispatch-receipt launched d-20261215-1410-abcd\n",
    )

    def fake(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(list(argv))
        return ok

    drift_a = (
        "doc-drift (demo-app): recent feature/CLI/config commits without doc updates"
    )
    stale_a = "doc-drift (demo-app): agent-practice-docs flagged stale/drifted docs"
    drift_b = (
        "doc-drift (second-app): recent feature/CLI/config commits without doc updates"
    )
    other = "events: hook-error"

    def escalate(now: float, *findings: str) -> None:
        _ = garden_escalate.escalate(
            "agent-practice", list(findings), now=now, exec_fn=fake
        )

    def digest(n: int) -> list[str]:
        return [f"{drift_a} x{n}", f"{stale_a} x2", f"{drift_b} x{n}", f"{other} x{n}"]

    for now, n in ((1000.0, 1), (8200.0, 2)):
        escalate(now, *digest(n))
    assert calls == []

    escalate(15400.0, *digest(3))
    assert len(calls) == 2
    doc_call, guard_call = calls[0], calls[1]
    assert doc_call[:3] == ["agent-ops", "dispatch", str(repo_a)]
    assert doc_call[4:] == [
        "--mode",
        "build",
        "--scope=docs-only",
        "--workload",
        "docs",
        "--name",
        "doc-garden-demo-app",
        "--receipt",
    ]
    assert all(
        tok in doc_call[3]
        for tok in ("Doc-garden pass for demo-app", "x3", "x2", "README", "gate: pass")
    )
    assert "garden-guardrails" in guard_call[3]

    assert not any(
        b.severity == "info"
        for b in briefs.list_briefs("agent-practice", include_resolved=True)
    )

    shared = json.loads(garden_docs_dispatch.cooldown_path().read_text("utf-8"))
    assert list(shared) == ["demo-app"]

    cross_scope = garden_docs_dispatch.run_doc_garden(
        None, [f"{drift_a} x4"], now=15500.0, exec_fn=fake
    )
    assert cross_scope == garden_docs_dispatch.DocGardenResult(())
    assert len(calls) == 2

    escalate(22600.0, f"{drift_a} x4", f"{drift_b} x4")
    assert len(calls) == 3
    assert calls[2][2] == str(repo_b)

    escalate(15400.0 + 3 * 86400, f"{drift_a} x5")
    assert len(calls) == 3

    escalate(15400.0 + 7 * 86400 + 1, f"{drift_a} x6")
    assert len(calls) == 4


@pytest.mark.parametrize(
    "output", [None, "", "dispatch-receipt queued q-20261215-1425-cafe\n" * 2]
)
def test_doc_garden_dispatch_failure_and_multi_repo_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str | None
) -> None:
    repos = [tmp_path / f"repo-{i}" for i in range(4)]
    for repo in repos:
        (repo / ".git").mkdir(parents=True)
    _setup_division(tmp_path, monkeypatch, *repos)

    def fail(_argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        return CommandResult(1, stderr="dispatch rejected")

    finding = "repo-0: agent-practice-docs check failed"
    for now in (1000.0, 8200.0, 15400.0):
        _ = garden_escalate.escalate("agent-practice", [finding], now=now, exec_fn=fail)

    decisions = [
        b for b in briefs.list_briefs("agent-practice") if b.severity == "decision"
    ]
    assert len(decisions) == 1
    assert finding in decisions[0].title
    assert not garden_docs_dispatch.cooldown_path().exists()

    dispatched_targets: list[str] = []

    def mixed(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        dispatched_targets.append(argv[2])
        if argv[2].endswith("repo-1"):
            if output is None:
                return CommandResult(1, stderr="queue full")
            return CommandResult(
                0, stdout=output or "dispatched old d-20261215-1425-cafe\n"
            )
        if argv[2].endswith("repo-0"):
            return CommandResult(
                0, stdout="dispatch-receipt launched d-20261215-1425-beef\n"
            )
        return CommandResult(0, stdout="dispatch-receipt queued q-20261215-1425-cafe\n")

    findings = [
        f"doc-drift (repo-{i}): recent feature/CLI/config commits without doc updates x1"
        for i in range(4)
    ]
    res = garden_docs_dispatch.run_doc_garden(
        "agent-practice", findings, now=20000.0, exec_fn=mixed
    )
    assert res == garden_docs_dispatch.DocGardenResult(
        dispatched=("repo-0",), failed=("repo-1",), queued=("repo-2",)
    )
    assert len(dispatched_targets) == 3
    saved = json.loads(garden_docs_dispatch.cooldown_path().read_text("utf-8"))
    if output is None:
        assert sorted(saved) == ["repo-0", "repo-2"]
        return
    assert sorted(saved) == ["repo-0", "repo-1", "repo-2"]
    assert garden_docs_dispatch.run_doc_garden(
        "agent-practice", findings[1:2], now=27200.0, exec_fn=mixed
    ) == garden_docs_dispatch.DocGardenResult(())
    assert len(dispatched_targets) == 3


@pytest.mark.parametrize("outcome", ["launch", "queue-json", "queue-text"])
def test_cli_doc_garden_mode_orchestrator_gate_and_failure_exit(
    outcome: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "cli-target"
    git = make_runner("git")
    assert git(["init", "-q", str(repo)]).returncode == 0
    _git_commit(repo, "src/my_cli.py", "OPT = 1\n", "feat: add flag")
    _setup_division(tmp_path, monkeypatch, repo)
    monkeypatch.setattr(garden_host, "scan_systemd_failed", lambda _run, **_k: [])
    monkeypatch.setenv("AGENT_OPS_NIGHTLY_REVIEW_DIR", str(tmp_path / "none"))

    dispatched: list[list[str]] = []
    reply = [
        CommandResult(0, stdout="dispatch-receipt launched d-20261215-1420-beef\n")
    ]

    def fake_dispatch(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        dispatched.append(list(argv))
        return reply[0]

    monkeypatch.setattr(garden_docs_dispatch, "_default_exec", fake_dispatch)

    parser = argparse.ArgumentParser()
    garden_cli.configure_parser(parser)
    base = ["--division", "ap", "--repos", str(repo), "--doc-garden", "--json"]

    monkeypatch.setenv("AGENT_OPS_MODE", "build")
    assert garden_cli.cmd_garden_args(parser.parse_args(base)) == 1
    assert "orchestration" in capsys.readouterr().err.lower()
    assert garden_cli.cmd_garden_args(parser.parse_args([*base, "--dry-run"])) == 0
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_payload["doc_garden_dispatched"] == ["cli-target"]
    assert dispatched == []
    monkeypatch.delenv("AGENT_OPS_MODE")

    reply[0] = CommandResult(1, stderr="boom")
    assert garden_cli.cmd_garden_args(parser.parse_args(base)) == 1
    fail_out = capsys.readouterr()
    assert json.loads(fail_out.out)["doc_garden_failed"] == ["cli-target"]
    assert "doc-garden dispatch failed" in fail_out.err

    queued = outcome != "launch"
    tag = "queued q" if queued else "launched d"
    reply[0] = CommandResult(0, stdout=f"dispatch-receipt {tag}-20261215-1420-beef\n")
    if outcome == "queue-text":
        assert garden_cli.cmd_garden_args(parser.parse_args(base[:-1])) == 0
        text = capsys.readouterr().out
        assert "doc-garden queued: cli-target" in text
        assert "doc-garden dispatched" not in text
    else:
        assert garden_cli.cmd_garden_args(parser.parse_args(base)) == 0
        live_payload = json.loads(capsys.readouterr().out)
        assert live_payload["doc_garden_dispatched"] == (
            [] if queued else ["cli-target"]
        )
        assert live_payload["doc_garden_queued"] == (["cli-target"] if queued else [])
        assert live_payload["doc_garden_failed"] == []

    assert garden_cli.cmd_garden_args(parser.parse_args(base)) == 0
    repeat_payload = json.loads(capsys.readouterr().out)
    assert repeat_payload["doc_garden_dispatched"] == []
    assert repeat_payload["doc_garden_queued"] == []
    assert len(dispatched) == 2
