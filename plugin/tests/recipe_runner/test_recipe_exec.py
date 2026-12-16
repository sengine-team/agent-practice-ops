"""Queue allowlisted recipes and run them without a worker pane."""

from __future__ import annotations

import json
import os
import signal
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

import pytest
from agent_ops import cli
from agent_ops.briefs import list_briefs
from agent_ops.dispatch_queue_store import entries
from agent_ops.recipe_exec.cli import command_argv, go, tick_lines
from agent_ops.recipe_exec.invoke import (
    GitCheckout,
    SubprocessRun,
    _record_pid,
    stop_recorded,
)
from agent_ops.recipe_exec.records import Record, check_timeout
from agent_ops.recipe_exec.report import LiveReporter
from agent_ops.recipe_exec.run import Services, execute_queued
from agent_ops.recipe_exec.store import append, load, queue_path, save
from agent_ops.recipe_runner.core import Escalation, GateBrief

SHA = "a" * 40
REPO = "/work/repo"
NOW = 1_767_000_000.0


class _Checkout:
    def __init__(self, head: str, porcelain: str = "") -> None:
        self.head = head
        self.porcelain = porcelain
        self.calls = 0

    def observe(self, repo: str) -> tuple[str, str]:
        self.calls += 1
        return self.head, self.porcelain


class _Process:
    def __init__(self, code: int | None = 0) -> None:
        self.code = code
        self.calls = 0
        self.argv: tuple[str, ...] = ()

    def run(
        self,
        argv: tuple[str, ...],
        *,
        cwd: str,
        timeout_s: float,
        log_path: str,
    ) -> int | None:
        self.calls += 1
        self.argv = argv
        Path(log_path).write_text("ran\n", encoding="utf-8")
        return self.code


class _Boom:
    def __init__(self) -> None:
        self.calls = 0

    def run(
        self,
        argv: tuple[str, ...],
        *,
        cwd: str,
        timeout_s: float,
        log_path: str,
    ) -> int | None:
        self.calls += 1
        if self.calls == 1:
            raise OSError("disk")
        Path(log_path).write_text("ran\n", encoding="utf-8")
        return 0


class _Down:
    def gate(self, record: Record, brief: GateBrief) -> str:
        return "b-test"

    def escalate(self, record: Record, escalation: Escalation) -> str:
        raise OSError("queue")


class _Reporter:
    def __init__(self) -> None:
        self.briefs: list[GateBrief] = []
        self.escalations: list[Escalation] = []

    def gate(self, record: Record, brief: GateBrief) -> str:
        self.briefs.append(brief)
        return "b-test"

    def escalate(self, record: Record, escalation: Escalation) -> str:
        self.escalations.append(escalation)
        return "q-test"


def _services(
    head: str = SHA, porcelain: str = "", code: int | None = 0
) -> tuple[Services, _Checkout, _Process, _Reporter]:
    checkout = _Checkout(head, porcelain)
    process = _Process(code)
    reporter = _Reporter()
    return Services(checkout, process, reporter), checkout, process, reporter


def _add(
    tmp_path: Path,
    recipe_id: str,
    argv: tuple[str, ...] = ("just", "ci"),
) -> Record:
    row = Record(
        id=recipe_id,
        repo=REPO,
        expected_sha=SHA,
        argv=argv,
        division="practice",
        timeout_s=30,
        status="queued",
        created=NOW,
        started=None,
        log_path=str(tmp_path / f"{recipe_id}.log"),
        brief_id="",
        dispatch_id="",
    )
    append(row)
    return row


def _run(
    services: Services, *, limit: int | None = None, recipe_id: str | None = None
) -> tuple[str, ...]:
    return execute_queued(
        services, now=NOW, limit=limit, recipe_id=recipe_id, isolate=limit is None
    )


@pytest.mark.parametrize("target", ["test-install", "install", "ci", "check"])
def test_queue_stores_just_recipes(target: str) -> None:
    code = cli.main(
        [
            "recipe",
            "queue",
            "--repo",
            REPO,
            "--sha",
            SHA,
            "--division",
            "practice",
            "--",
            "just",
            target,
        ]
    )
    assert code == 0
    assert load()[0].argv == ("just", target)
    assert load()[0].status == "queued"


def test_queue_strips_one_separator() -> None:
    assert command_argv(["--", "just", "ci"]) == ("just", "ci")
    assert command_argv(["just", "check"]) == ("just", "check")


def test_queue_push_record() -> None:
    code = cli.main(
        [
            "recipe",
            "queue",
            "--repo",
            REPO,
            "--sha",
            SHA,
            "--division",
            "practice",
            "--",
            "git",
            "push",
            "origin",
            "master",
        ]
    )
    assert code == 0
    assert load()[0].argv == ("git", "push", "origin", "master")


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        (
            [
                "--repo",
                "relative",
                "--sha",
                SHA,
                "--division",
                "practice",
                "--",
                "just",
                "ci",
            ],
            "absolute",
        ),
        (
            [
                "--repo",
                REPO,
                "--sha",
                "abc",
                "--division",
                "practice",
                "--",
                "just",
                "ci",
            ],
            "commit",
        ),
        (
            [
                "--repo",
                REPO,
                "--sha",
                SHA,
                "--division",
                "practice",
                "--",
                "just",
                "build",
            ],
            "allowlisted",
        ),
        (
            ["--repo", REPO, "--sha", SHA, "--division", "a\nb", "--", "just", "ci"],
            "division",
        ),
        (
            [
                "--repo",
                REPO,
                "--sha",
                SHA,
                "--division",
                "practice",
                "--timeout",
                "0",
                "--",
                "just",
                "ci",
            ],
            "timeout",
        ),
        (["--repo", REPO, "--sha", SHA, "--division", "practice"], "command"),
        (
            [
                "--repo",
                REPO,
                "--sha",
                SHA,
                "--division",
                "practice",
                "--",
                "git",
                "push",
                "--force",
            ],
            "allowlisted",
        ),
    ],
)
def test_queue_rejects(
    extra: list[str], match: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["recipe", "queue", *extra]) == 2
    assert match in capsys.readouterr().err
    assert load() == ()


def test_worker_can_list_but_not_queue_or_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-worker")
    queued = cli.main(
        [
            "recipe",
            "queue",
            "--repo",
            REPO,
            "--sha",
            SHA,
            "--division",
            "practice",
            "--",
            "just",
            "ci",
        ]
    )
    assert queued == 1
    assert "worker" in capsys.readouterr().err
    assert cli.main(["recipe", "list"]) == 0
    assert cli.main(["recipe", "run"]) == 1
    assert load() == ()


def test_list_text_and_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["recipe", "list"]) == 0
    assert capsys.readouterr().out == "No recipes.\n"
    assert (
        cli.main(
            [
                "recipe",
                "queue",
                "--repo",
                REPO,
                "--sha",
                SHA,
                "--division",
                "practice",
                "--",
                "just",
                "ci",
            ]
        )
        == 0
    )
    _ = capsys.readouterr()
    assert cli.main(["recipe", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed[0]["argv"] == ["just", "ci"]


def test_run_empty_messages(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["recipe", "run"]) == 0
    assert capsys.readouterr().out == "No queued recipes.\n"
    assert cli.main(["recipe", "run", "--id", "r-missing"]) == 0
    assert capsys.readouterr().out == "No recipes.\n"


def test_pass_files_gate_and_does_not_repeat(tmp_path: Path) -> None:
    _add(tmp_path, "r-one")
    services, _checkout, process, reporter = _services()
    first = _run(services)
    assert first == ("passed r-one b-test gate: pass just ci",)
    assert process.calls == 1
    assert reporter.briefs[0].summary.startswith(f"Exit 0 at {SHA}.")
    assert _run(services) == ()
    assert process.calls == 1
    assert load()[0].status == "passed"


@pytest.mark.parametrize("porcelain", [" M file\n", "?? new\n"])
def test_dirty_tree_does_not_run(tmp_path: Path, porcelain: str) -> None:
    _add(tmp_path, "r-one")
    services, _checkout, process, reporter = _services(porcelain=porcelain)
    lines = _run(services)
    assert lines == ("escalated r-one q-test dirty-tree",)
    assert process.calls == 0
    assert reporter.escalations[0].reason == "dirty-tree"
    assert Path(load()[0].log_path).read_text(encoding="utf-8").startswith("HEAD")


def test_sha_drift_does_not_run(tmp_path: Path) -> None:
    _add(tmp_path, "r-one")
    services, _checkout, process, _reporter = _services(head="b" * 40)
    assert _run(services) == ("escalated r-one q-test sha-drift",)
    assert process.calls == 0


def test_nonzero_exit_escalates_with_log(tmp_path: Path) -> None:
    row = _add(tmp_path, "r-one")
    services, _checkout, _process, reporter = _services(code=2)
    assert _run(services) == ("escalated r-one q-test nonzero-exit",)
    assert reporter.escalations[0].log_path == row.log_path
    assert load()[0].status == "escalated"


def test_timeout_escalates(tmp_path: Path) -> None:
    _add(tmp_path, "r-one")
    services, _checkout, process, _reporter = _services(code=None)
    assert _run(services) == ("escalated r-one q-test timeout",)
    assert process.calls == 1


def test_push_uses_pinned_refspec(tmp_path: Path) -> None:
    _add(tmp_path, "r-one", ("git", "push", "origin", "master"))
    services, _checkout, process, _reporter = _services()
    assert _run(services)[0].startswith("passed ")
    assert process.argv[-1] == f"{SHA}:refs/heads/master"
    assert "--force" not in process.argv


def test_stop_recorded_skips_a_reused_pid(tmp_path: Path) -> None:
    log = tmp_path / "sleep.log"
    proc = _sleeping(log)
    try:
        Path(f"{log}.pid").write_text(f"{proc.pid} 0\n", encoding="utf-8")
        stop_recorded(str(log))
        assert proc.poll() is None
        assert not Path(f"{log}.pid").exists()
    finally:
        _stop_test_process(proc)


def test_overdue_running_does_not_start_again(tmp_path: Path) -> None:
    row = _add(tmp_path, "r-one")
    save((replace(row, status="running", started=NOW - 100),))
    services, _checkout, process, _reporter = _services()
    proc = _sleeping(Path(row.log_path))
    try:
        assert _run(services) == ("escalated r-one q-test timeout",)
        assert process.calls == 0
        saved = load()[0]
        assert saved.status == "escalated"
        assert saved.started == NOW - 100
        proc.wait(timeout=2)
    finally:
        _stop_test_process(proc)


def test_failed_overdue_stays_due(tmp_path: Path) -> None:
    row = _add(tmp_path, "r-one")
    save((replace(row, status="running", started=NOW - 100),))
    services = Services(_Checkout(SHA), _Process(), _Down())
    lines = _run(services)
    assert lines[0].startswith("recipes: r-one ")
    saved = load()[0]
    assert saved.status == "running"
    assert saved.started == NOW - 100


def test_limit_leaves_the_next_recipe_queued(tmp_path: Path) -> None:
    _add(tmp_path, "r-one")
    _add(tmp_path, "r-two")
    services, _checkout, process, _reporter = _services()
    assert len(_run(services, limit=1)) == 1
    assert process.calls == 1
    assert [row.status for row in load()] == ["passed", "queued"]


def test_run_continues_after_one_failure(tmp_path: Path) -> None:
    _add(tmp_path, "r-one")
    _add(tmp_path, "r-two")
    reporter = _Reporter()
    lines = execute_queued(
        Services(_Checkout(SHA), _Boom(), reporter),
        now=NOW,
        limit=None,
        recipe_id=None,
        isolate=True,
    )
    assert lines[0].startswith("recipes: r-one ")
    assert lines[1].startswith("passed r-two ")
    assert [row.status for row in load()] == ["running", "passed"]


def test_go_integrates_before_one_recipe(tmp_path: Path) -> None:
    _add(tmp_path, "r-one")
    _add(tmp_path, "r-two")
    services, _checkout, process, _reporter = _services()
    seen: list[str] = []

    def integrate() -> int:
        seen.append("integrate")
        return 7

    code = go(integrate, seen.append, now=NOW, services=services)
    assert code == 7
    assert seen[0] == "integrate"
    assert seen[1].startswith("passed r-one ")
    assert process.calls == 1
    assert load()[1].status == "queued"


def test_bad_queue_is_reported_and_kept() -> None:
    path = queue_path()
    path.parent.mkdir(parents=True)
    body = '[{"timeout_s": true}]\n'
    path.write_text(body, encoding="utf-8")
    lines = tick_lines(now=NOW)
    assert lines[0].startswith("recipes:")
    assert path.read_text(encoding="utf-8") == body


def test_timeout_rejects_bool_and_out_of_range() -> None:
    assert check_timeout(1) == 1
    with pytest.raises(ValueError, match="finite"):
        check_timeout(True)
    with pytest.raises(ValueError, match="6 hours"):
        check_timeout(21_601)


def test_tick_dispatches_calls_go(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []

    def hooked(then: Callable[[], int], write: Callable[[str], None]) -> int:
        seen.append(then.__name__)
        code = then()
        write("recipe-tick")
        return code

    monkeypatch.setattr(cli.recipe_exec, "go", hooked)
    assert cli.main(["tick-dispatches"]) == 0
    assert seen == ["cmd_tick_dispatches"]
    assert "recipe-tick" in capsys.readouterr().out


def test_idle_tick_dispatches_stays_quiet(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["tick-dispatches"]) == 0
    assert "recipe" not in capsys.readouterr().out


def test_failed_status_is_dirty(tmp_path: Path) -> None:
    _add(tmp_path, "r-one")
    services, _checkout, process, _reporter = _services(porcelain="git status failed\n")
    assert _run(services) == ("escalated r-one q-test dirty-tree",)
    assert process.calls == 0


def test_live_reporter_files_gate_and_one_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    woken: list[str] = []

    def wake(target: str, _reason: str) -> str:
        woken.append(target)
        return ""

    monkeypatch.setattr("agent_ops.briefs.desk_hook.wake", wake)
    row = _add(tmp_path, "r-live")
    log = Path(row.log_path)
    log.write_text("boom\n", encoding="utf-8")
    reporter = LiveReporter()
    brief = GateBrief("gate: pass just ci", f"Exit 0 at {SHA}. Log: {row.log_path}")
    brief_id = reporter.gate(row, brief)
    assert brief_id.startswith("b-")
    assert woken == []
    found = list_briefs("practice")
    assert found[0].id == brief_id
    assert found[0].severity == "info"
    escalation = Escalation(
        "nonzero-exit", row.recipe(), "just ci exited with status 1.", row.log_path
    )
    first = reporter.escalate(row, escalation)
    assert reporter.escalate(row, escalation) == first
    queued = entries()
    assert queued[0].name == "recipe-r-live"
    assert queued[0].mode == "build"
    assert queued[0].division == "practice"
    assert "boom" in queued[0].task
    assert row.log_path in queued[0].task


def test_git_failure_does_not_look_clean(tmp_path: Path) -> None:
    head, porcelain = GitCheckout().observe(str(tmp_path / "missing"))
    assert head == ""
    assert porcelain == "git status failed\n"
    _add(tmp_path, "r-one")
    services = Services(GitCheckout(), _Process(), _Reporter())
    # Point the record at a missing repo by replacing it before the run.
    save((replace(load()[0], repo=str(tmp_path / "missing")),))
    lines = _run(services)
    assert lines == ("escalated r-one q-test sha-drift",)
    assert services.process.calls == 0


def test_real_checkout_true_and_timeout(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "master")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "f").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "f")
    _git(repo, "commit", "-m", "init")
    sha = _git(repo, "rev-parse", "HEAD")
    head, porcelain = GitCheckout().observe(str(repo))
    assert head == sha
    assert porcelain == ""
    (repo / "g").write_text("y\n", encoding="utf-8")
    head, dirty = GitCheckout().observe(str(repo))
    assert head == sha
    assert dirty
    log = tmp_path / "true.log"
    assert (
        SubprocessRun().run(
            ("/usr/bin/true",), cwd=str(repo), timeout_s=5, log_path=str(log)
        )
        == 0
    )
    missing = tmp_path / "missing.log"
    code = SubprocessRun().run(
        ("/usr/bin/true",),
        cwd=str(tmp_path / "absent"),
        timeout_s=5,
        log_path=str(missing),
    )
    assert code == 127
    assert missing.read_text(encoding="utf-8")
    slept = tmp_path / "sleep.log"
    timed = SubprocessRun().run(
        ("/bin/sleep", "30"), cwd=str(repo), timeout_s=0.2, log_path=str(slept)
    )
    assert timed is None
    assert not Path(f"{slept}.pid").exists()


def _sleeping(log: Path) -> subprocess.Popen[bytes]:
    proc = subprocess.Popen(
        ["/bin/sleep", "30"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    _record_pid(log, proc.pid)
    recorded = Path(f"{log}.pid").read_text(encoding="utf-8").split()
    assert recorded[0] == str(proc.pid)
    assert recorded[1].isdecimal()
    return proc


def _stop_test_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()
    _ = proc.wait(timeout=2)


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()
