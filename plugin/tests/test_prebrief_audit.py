"""Pre-brief Sprawl and test-audit checks before a completion brief."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import cli, hook
from agent_ops.briefs import briefs_dir
from agent_ops.prebrief_audit import AuditOptions, audit, stop_reason
from agent_ops.prebrief_repo import CommandResult, default_run

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _init_repo(repo: Path) -> None:
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "init")


def _git_path(bin_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git = shutil.which("git")
    assert git is not None
    bin_dir.mkdir(parents=True, exist_ok=True)
    bin_dir.joinpath("git").symlink_to(git)
    monkeypatch.setenv("PATH", str(bin_dir))


def _sprawl_stub(bin_dir: Path, payload: str, code: int) -> None:
    script = bin_dir / "agent-practice-sprawl"
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"sys.stdout.write({json.dumps(payload)})\n"
        "sys.stdout.write('\\n')\n"
        f"raise SystemExit({code})\n",
        encoding="utf-8",
    )
    script.chmod(0o755)


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _git_path(tmp_path / "bin", monkeypatch)
    return repo


def _fail_json() -> str:
    return json.dumps(
        {
            "findings": [
                {
                    "kind": "module-budget",
                    "identity": "agent_ops.cli",
                    "detail": "over budget",
                    "severity": "fail",
                }
            ]
        }
    )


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
    _sprawl_stub(tmp_path / "bin", _fail_json(), 1)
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
    _sprawl_stub(tmp_path / "bin", payload, 0)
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


def test_sibling_builds_script_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects = tmp_path / "projects"
    repo = projects / "agent-practice-ops"
    repo.mkdir(parents=True)
    _init_repo(repo)
    _git_path(tmp_path / "bin", monkeypatch)
    builds = projects / "agent-practice-builds" / "scripts"
    builds.mkdir(parents=True)
    (builds / "test_audit.py").write_text(
        "import json\nprint(json.dumps({'findings': []}))\nraise SystemExit(0)\n",
        encoding="utf-8",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_b.py").write_text(
        "def test_b():\n    assert 1 == 1\n", encoding="utf-8"
    )
    report = audit(repo)
    assert report.passed
    assert report.test_audit == "pass"
    assert report.changed_files == ("tests/test_b.py",)


def test_stop_requires_opt_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text("[growth]\n", encoding="utf-8")
    _sprawl_stub(tmp_path / "bin", _fail_json(), 1)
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
    _sprawl_stub(tmp_path / "bin", _fail_json(), 1)
    reason = stop_reason(str(repo), {"AGENT_OPS_PREBRIEF_AUDIT": "1"})
    assert "agent_ops.cli" in reason
    assert "agent-ops check-worker" in reason


def test_untracked_marker_opts_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text("[growth]\n", encoding="utf-8")
    _sprawl_stub(tmp_path / "bin", _fail_json(), 1)
    marker = repo / ".claude" / "agent-ops-prebrief-audit.local"
    marker.parent.mkdir()
    marker.write_text("\n", encoding="utf-8")
    assert "over budget" in stop_reason(str(repo), {})


def test_tracked_marker_does_not_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text("[growth]\n", encoding="utf-8")
    _sprawl_stub(tmp_path / "bin", _fail_json(), 1)
    marker = repo / ".claude" / "agent-ops-prebrief-audit.local"
    marker.parent.mkdir()
    marker.write_text("\n", encoding="utf-8")
    _git(repo, "add", ".claude/agent-ops-prebrief-audit.local")
    _git(repo, "commit", "-q", "-m", "track marker")
    assert stop_reason(str(repo), {}) == ""


def test_receipt_skips_a_second_sprawl_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text("[growth]\n", encoding="utf-8")
    _sprawl_stub(tmp_path / "bin", json.dumps({"findings": []}), 0)
    assert audit(repo, AuditOptions(save_receipt=True)).passed

    def fail_if_sprawl(
        argv: Sequence[str], *, cwd: Path, timeout: float
    ) -> CommandResult:
        if Path(argv[0]).name == "agent-practice-sprawl":
            return CommandResult(1, _fail_json(), "")
        return default_run(argv, cwd=cwd, timeout=timeout)

    reason = stop_reason(
        str(repo), {"AGENT_OPS_PREBRIEF_AUDIT": "1"}, run=fail_if_sprawl
    )
    assert reason == ""


def test_check_worker_json_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    (repo / "agent-practice-sprawl.toml").write_text("[growth]\n", encoding="utf-8")
    _sprawl_stub(tmp_path / "bin", _fail_json(), 1)
    code = cli.main(["check-worker", "--root", str(repo), "--json"], cwd=str(repo))
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["passed"] is False
    assert payload["sprawl"] == "fail"
    assert payload["findings"][0]["identity"] == "agent_ops.cli"


def test_stop_hook_blocks_before_the_auto_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = json.loads((FIXTURES / "claude-stop.json").read_text(encoding="utf-8"))
    payload = data["payload"]
    payload["cwd"] = str(tmp_path)
    monkeypatch.setattr(hook, "stop_reason", lambda _cwd, _env: "fix the audit")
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
