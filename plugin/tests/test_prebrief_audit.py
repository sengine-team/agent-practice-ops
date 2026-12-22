"""Pre-brief Sprawl and test-audit checks before a completion brief."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _prebrief_helpers import (
    _fail_json,
    _git,
    _git_path,
    _init_repo,
    _repo,
    _tool_stub,
)
from agent_ops import cli, hook, prebrief_audit
from agent_ops.briefs import briefs_dir
from agent_ops.prebrief_audit import AuditOptions, audit, stop_reason
from agent_ops.prebrief_repo import CommandResult, default_run

if TYPE_CHECKING:
    from collections.abc import Sequence


FIXTURES = Path(__file__).parent / "fixtures"


def test_absent_tools_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path, monkeypatch)
    report = audit(repo)
    assert report.passed
    assert report.sprawl == "skipped"
    assert report.test_audit == "skipped"


def test_sprawl_fail_finding_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text(
        "[growth]\nmode = 'enforce'\n", encoding="utf-8"
    )
    _tool_stub(tmp_path / "bin", _fail_json(), 1)
    report = audit(repo)
    assert not report.passed
    assert report.sprawl == "fail"
    assert report.findings[0].identity == "agent_ops.cli"
    assert report.findings[0].detail == "over budget"


def test_sprawl_warnings_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text(
        "mode = 'observe'\n", encoding="utf-8"
    )
    payload = json.dumps(
        {
            "findings": [
                {
                    "kind": "large-file",
                    "identity": "cli.py",
                    "detail": "800 lines",
                    "severity": "warn",
                }
            ]
        }
    )
    _tool_stub(tmp_path / "bin", payload, 0)
    report = audit(repo)
    assert report.passed
    assert report.sprawl == "pass"
    assert report.findings == ()


def test_missing_sprawl_command_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text("[growth]\n", encoding="utf-8")
    report = audit(repo)
    assert not report.passed
    assert report.findings[0].identity == "agent-practice-sprawl"


def test_test_audit_finding_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    script_dir = repo / "scripts"
    script_dir.mkdir()
    (script_dir / "test_audit.py").write_text(
        "import json\n"
        "print(json.dumps({'findings': ["
        "{'path': 'tests/test_a.py', 'line': 4, 'lang': 'python', "
        "'kind': 'assertionless', 'detail': 'no assert'}]}))\n"
        "raise SystemExit(1)\n",
        encoding="utf-8",
    )
    _git(repo, "checkout", "-q", "-b", "work")
    tests = repo / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text(
        "def test_a():\n    return None\n", encoding="utf-8"
    )
    _git(repo, "add", "tests/test_a.py", "scripts/test_audit.py")
    _git(repo, "commit", "-q", "-m", "add test")
    (repo / "tests" / "test_new.py").write_text(
        "def test_new():\n    return None\n", encoding="utf-8"
    )
    report = audit(repo)
    assert not report.passed
    assert report.test_audit == "fail"
    assert "tests/test_a.py" in report.changed_files
    assert "tests/test_new.py" in report.changed_files
    assert report.findings[0].source == "test-audit"
    assert "no assert" in report.findings[0].detail


@pytest.mark.parametrize("script", ["audit_tests.py", "test_audit.py"])
def test_sibling_builds_script_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    projects = tmp_path / "projects"
    repo = projects / "agent-practice-ops"
    repo.mkdir(parents=True)
    _init_repo(repo)
    _git_path(tmp_path / "bin", monkeypatch)
    builds = projects / "agent-practice-builds" / "scripts"
    builds.mkdir(parents=True)
    (repo / "production.py").write_text("pass")
    paths = (
        ["tests/test_b.py"]
        if script == "audit_tests.py"
        else ["production.py", "tests/test_b.py"]
    )
    (builds / script).write_text(
        f"import json, sys\nassert sys.argv[1:] == {['--json', '--', *paths]!r}\n"
        "print(json.dumps({'findings': []}))\n",
        encoding="utf-8",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_b.py").write_text(
        "def test_b():\n    assert 1 == 1\n", encoding="utf-8"
    )
    report = audit(repo)
    assert report.passed
    assert report.test_audit == "pass"
    assert report.changed_files == ("production.py", "tests/test_b.py")


def test_stop_requires_opt_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text("[growth]\n", encoding="utf-8")
    _tool_stub(tmp_path / "bin", _fail_json(), 1)
    assert stop_reason(str(repo), {}) == ""


def test_stop_blocks_when_the_worktree_cannot_be_resolved(tmp_path: Path) -> None:
    reason = stop_reason(str(tmp_path), {"AGENT_OPS_PREBRIEF_AUDIT": "1"})
    assert "could not be resolved" in reason
    assert "agent-ops check-worker" in reason


def test_stop_blocks_when_opted_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text("[growth]\n", encoding="utf-8")
    _tool_stub(tmp_path / "bin", _fail_json(), 1)
    reason = stop_reason(str(repo), {"AGENT_OPS_PREBRIEF_AUDIT": "1"})
    assert "agent_ops.cli" in reason
    assert "agent-ops check-worker" in reason


@pytest.mark.parametrize("tracked", [True, False])
def test_only_untracked_marker_opts_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tracked: bool
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text("[growth]\n", encoding="utf-8")
    _tool_stub(tmp_path / "bin", _fail_json(), 1)
    marker = repo / ".claude" / "agent-ops-prebrief-audit.local"
    marker.parent.mkdir()
    marker.write_text("\n", encoding="utf-8")
    if tracked:
        _git(repo, "add", ".claude/agent-ops-prebrief-audit.local")
    reason = stop_reason(str(repo), {})
    assert (reason == "") if tracked else ("over budget" in reason)


def test_receipt_skips_a_second_sprawl_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text("[growth]\n", encoding="utf-8")
    _tool_stub(tmp_path / "bin", json.dumps({"findings": []}), 0)
    assert audit(repo, AuditOptions(save_receipt=True)).passed

    def fail_if_sprawl(
        argv: Sequence[str], *, cwd: Path, timeout: float
    ) -> CommandResult:
        if Path(argv[0]).name == "agent-practice-sprawl" and "check" in argv:
            return CommandResult(1, _fail_json(), "")
        return default_run(argv, cwd=cwd, timeout=timeout)

    opted_in = {"AGENT_OPS_PREBRIEF_AUDIT": "1"}
    assert stop_reason(str(repo), opted_in, run=fail_if_sprawl) == ""
    _tool_stub(tmp_path / "bin", _fail_json(), 1)
    assert "over budget" in stop_reason(str(repo), opted_in, run=fail_if_sprawl)
    _tool_stub(tmp_path / "bin", json.dumps({"findings": []}), 0)
    (repo / "agent-practice-sprawl.toml").write_text("changed")
    assert "over budget" in stop_reason(str(repo), opted_in, run=fail_if_sprawl)


def test_check_worker_json_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text("[growth]\n", encoding="utf-8")
    _tool_stub(tmp_path / "bin", _fail_json(), 1)
    nested = repo / "nested"
    nested.mkdir()
    code = cli.main(["check-worker", "--root", str(nested), "--json"], cwd=str(repo))
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["passed"] is False
    assert payload["sprawl"] == "fail"
    assert payload["findings"][0]["identity"] == "agent_ops.cli"
    assert payload["findings"][-1]["severity"] == "warn"
    assert "verification-receipt" in payload["findings"][-1]["detail"]


@pytest.mark.parametrize(
    ("mode", "verify_exit", "expected"), [("", 0, 0), ("", 1, 0), ("enforce", 1, 1)]
)
def test_check_worker_receipts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    verify_exit: int,
    expected: int,
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "worker")
    _git(repo, "commit", "--allow-empty", "-m", "integration advanced")
    _git(repo, "switch", "worker")
    _git(repo, "commit", "--allow-empty", "-m", "worker change")
    tip = _git(repo, "rev-parse", "HEAD")
    repo_path = str(repo.resolve())
    config = tmp_path / "config" / "agent-ops" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(
        f"[receipts]\nmode = {mode!r}\n" if mode else "[receipts]\n", encoding="utf-8"
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent.parent))
    _tool_stub(
        tmp_path / "bin",
        "missing: feature.md",
        verify_exit,
        command="verification-receipt",
        args=["verify", "--repo", repo_path, "--sha", tip, "--base", base],
    )
    assert cli.main(["check-worker"], cwd=str(repo)) == expected
    output = capsys.readouterr().out
    if verify_exit:
        severity = "fail" if expected else "warn"
        assert (
            f"{severity} receipts verification-receipt: missing: feature.md" in output
        )
    else:
        assert "verification-receipt" not in output


def test_stop_hook_blocks_before_the_auto_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = json.loads((FIXTURES / "claude-stop.json").read_text(encoding="utf-8"))
    payload = data["payload"]
    payload["cwd"] = str(tmp_path)
    monkeypatch.setattr(
        prebrief_audit, "stop_reason", lambda _cwd, _env: "fix the audit"
    )
    monkeypatch.setattr(hook, "progress_stamp", lambda _run, _repos: (0.0, ""))
    reply = hook.handle(
        "claude",
        "Stop",
        payload,
        environ={
            "AGENT_OPS_DISPATCH_ID": "d-test",
            "AGENT_OPS_DIVISION": "agent-practice",
        },
        now=10,
    )
    parsed = json.loads(reply)
    assert parsed["decision"] == "block"
    assert parsed["reason"] == "fix the audit"
    assert list(briefs_dir().glob("*.json")) == []


def test_audit_fails_when_sprawl_toml_conflicts_with_master(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text(
        "budget_lines = 1\n", encoding="utf-8"
    )
    _git(repo, "add", "agent-practice-sprawl.toml")
    _git(repo, "commit", "-q", "-m", "base sprawl")
    _git(repo, "switch", "-c", "worker")
    (repo / "agent-practice-sprawl.toml").write_text(
        "budget_lines = 2\n", encoding="utf-8"
    )
    _git(repo, "add", "agent-practice-sprawl.toml")
    _git(repo, "commit", "-q", "-m", "worker sprawl")
    _git(repo, "switch", "master")
    (repo / "agent-practice-sprawl.toml").write_text(
        "budget_lines = 3\n", encoding="utf-8"
    )
    _git(repo, "add", "agent-practice-sprawl.toml")
    _git(repo, "commit", "-q", "-m", "master sprawl")
    _git(repo, "switch", "worker")
    report = audit(repo)
    assert not report.passed
    conflict = next(item for item in report.findings if item.identity == "merge")
    assert conflict.severity == "fail"
    assert "agent-practice-sprawl.toml" in conflict.detail


def test_audit_passes_when_branch_merges_cleanly_onto_master(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    _git(repo, "switch", "-c", "worker")
    (repo / "worker.txt").write_text("worker\n", encoding="utf-8")
    _git(repo, "add", "worker.txt")
    _git(repo, "commit", "-q", "-m", "worker file")
    _git(repo, "switch", "master")
    (repo / "master.txt").write_text("master\n", encoding="utf-8")
    _git(repo, "add", "master.txt")
    _git(repo, "commit", "-q", "-m", "master file")
    _git(repo, "switch", "worker")
    report = audit(repo)
    assert report.passed
    assert all(item.identity != "merge" for item in report.findings)


def test_audit_checks_local_master_when_origin_head_is_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "-q", "--bare", "-b", "master")
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text(
        "budget_lines = 1\n", encoding="utf-8"
    )
    _git(repo, "add", "agent-practice-sprawl.toml")
    _git(repo, "commit", "-q", "-m", "base sprawl")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "origin", "master")
    _git(repo, "remote", "set-head", "origin", "master")
    _git(repo, "switch", "-c", "worker")
    (repo / "agent-practice-sprawl.toml").write_text(
        "budget_lines = 2\n", encoding="utf-8"
    )
    _git(repo, "add", "agent-practice-sprawl.toml")
    _git(repo, "commit", "-q", "-m", "worker sprawl")
    _git(repo, "switch", "master")
    (repo / "agent-practice-sprawl.toml").write_text(
        "budget_lines = 3\n", encoding="utf-8"
    )
    _git(repo, "add", "agent-practice-sprawl.toml")
    _git(repo, "commit", "-q", "-m", "master sprawl")
    _git(repo, "switch", "worker")
    report = audit(repo)
    assert not report.passed
    conflict = next(item for item in report.findings if item.identity == "merge")
    assert "agent-practice-sprawl.toml" in conflict.detail
