"""Run cleanups on the machine they clean: garden and host-local tasks stay local."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr, init_repo
from agent_ops import (
    admission,
    cli,
    dispatch_offload,
    dispatch_worker,
    divisions,
    offload,
    offload_guard,
)
from test_offload_keep_local import _env

if TYPE_CHECKING:
    from pathlib import Path

_HOSTS = """\
[offload_policy]
default_machine = "auto"

[[offload]]
name = "laptop"
enabled = true
ssh_host = "laptop.example"
herdr_machine = "laptop-herdr"
cpu_cores = 16
ram_gb = 64
workload_classes = ["investigate", "review", "garden", "build"]
repo_root = "/srv/work/app"
keep_warm_repos = false
sync_on_dispatch = false
"""

CHEATSHEET_GARDEN_TASK = (
    "Reap run-r-20261213-1608-3815-* worktrees and run/r-20261213-1608-3815/* "
    "branches only if merged into master via git-cleanup; report "
    "dispatch-d-2026121* worktrees without deleting."
)
ROOTS = ("/main/projects", "/main/state")


@pytest.fixture
def hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _env(tmp_path, monkeypatch, _HOSTS)


@pytest.mark.usefixtures("hosts")
def test_garden_stays_local_and_refuses_a_named_remote_host() -> None:
    job = ("Prune merged branches.", "garden", None)
    for asked in ("", "auto", "offload"):
        machine, why = dispatch_offload.launch_machine(asked, False, job)
        assert (machine, why) == ("local", offload_guard.GARDEN_REASON)
    assert dispatch_offload.launch_machine("local", False, job) == ("local", "")
    with pytest.raises(ValueError, match=offload_guard.GARDEN_REASON):
        _ = dispatch_offload.launch_machine("laptop", False, job)
    build = ("Per h-20261215-0228-83c9, prune merged branches.", "build", None)
    assert dispatch_offload.launch_machine("", False, build) == ("auto", "")
    assert dispatch_offload.launch_machine("offload", False, build) == ("offload", "")
    assert dispatch_offload.launch_machine("laptop", False, build) == ("laptop", "")


@pytest.mark.parametrize(
    ("task", "expect"),
    [
        (CHEATSHEET_GARDEN_TASK, "run-r-20261213-1608-3815-*"),
        (
            "Delete run/r-20261213-1608-3815/* once merged.",
            "run/r-20261213-1608-3815/*",
        ),
        ("List every dispatch/* branch.", "dispatch/*"),
        (
            "Tidy /home/user/Work/demo-app.",
            "/home/user/Work/demo-app",
        ),
        ("Clear ~/Work/scratch.", "~/Work/scratch"),
        ("Inspect .git/agent-ops/run/ledger.jsonl.", "run ledger"),
        ("Recurring garden finding: ledger (se-llm): 5 stall.", "run ledger"),
        ("Remove /run/media/user/BACKUP/old.", "/run/media/user"),
        ("Check the bar in gui-sandbox.", "gui-sandbox"),
        ("Take a screenshot of the panel.", "screenshot"),
        ("Confirm the live panes recover.", "live panes"),
        ("Read journalctl for the timer.", "journalctl"),
        ("Run ./install.sh after the merge.", "install.sh"),
        ("Reinstall agent-ops and test it.", "Reinstall"),
        ("Finish with just install.", "just install"),
        ("uv tool install the CLI.", "uv tool install"),
        (
            'Run agent-ops handoff done --note "all done" h-20261215-0228-83c9.',
            "h-20261215-0228-83c9",
        ),
        (
            "Read the open handoff: `h-20261214-0402-fbcb`.",
            "reads handoff h-20261214-0402-fbcb",
        ),
        ('Read handoff "h-20261214-0402-fbcb".', "reads handoff h-20261214-0402-fbcb"),
        ("Close handoff h-20261214-0402-fbcb.", "reads handoff h-20261214-0402-fbcb"),
        (
            "Open handoffs/h-20261214-0402-fbcb.json.",
            "reads handoff h-20261214-0402-fbcb",
        ),
        ("Read h-20261214-0402-fbcb.", "reads handoff h-20261214-0402-fbcb"),
        ("Per h-20261215-0228-83c9, push master to origin.", "pushes"),
        ("Per h-20261215-0228-83c9, run ./install.sh.", "install.sh"),
        ("Per h-20261215-0228-83c9, read /main/state/handoffs.", "/main/state"),
    ],
)
def test_host_local_tasks_are_named(task: str, expect: str) -> None:
    assert expect in offload_guard.main_only_reason(task, "build", ROOTS)


@pytest.mark.parametrize(
    "task",
    [
        "Fix lint in plugin/scripts/agent_ops/cli.py.",
        "Make the run/stop button label clearer.",
        "Document how https://example.com/home/docs explains install steps.",
        "Rename the dispatcher module.",
        "Per b-20261215-0156-e488 and standing order h-20261215-0228-83c9, fix lint.",
        "Standing build order h-20261215-0228-39bd: update tests.",
        "Research task (h-20261215-0230-68ba): fetch and read docs.",
        "Read-only backlog review for open handoff h-20261215-0228-e438.",
    ],
)
def test_portable_tasks_may_leave(task: str) -> None:
    assert offload_guard.main_only_reason(task, "build", ROOTS) == ""


def _dry_run_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = init_repo(tmp_path)
    _ = (repo / "pyproject.toml").write_text(
        '[project]\nname = "app"\n', encoding="utf-8"
    )

    def boom(*_a: object, **_k: object) -> object:
        raise AssertionError("dry-run launched a worker")

    monkeypatch.setattr(dispatch_worker, "make_runner", boom)
    monkeypatch.setattr(dispatch_worker, "start_agent_verified", boom)
    probe = offload.ProbeResult(True, 10.0, 10.0, 0, "")
    monkeypatch.setattr(offload, "probe_host", lambda host, _ssh=None: probe)
    monkeypatch.setattr(
        offload, "probe_local", lambda: offload.ProbeResult(True, 80.0, 70.0, 0, "")
    )
    return repo


@pytest.mark.usefixtures("hosts")
def test_dry_run_prints_why_the_dispatch_stays_local(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _dry_run_env(tmp_path, monkeypatch)
    base = ["dispatch", str(repo), "Prune merged branches.", "--dry-run"]
    assert cli.main([*base, "--mode", "garden"]) == 0
    out = capsys.readouterr().out
    assert "machine=local" in out
    assert f"kept local: {offload_guard.GARDEN_REASON}" in out
    shot = ["dispatch", str(repo), "Take a screenshot of the bar.", "--dry-run"]
    assert cli.main([*shot, "--mode", "investigate"]) == 0
    out = capsys.readouterr().out
    assert "kept local: the task needs a live check (screenshot)" in out


@pytest.mark.usefixtures("hosts")
def test_ssh_alias_resolves_to_the_configured_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _dry_run_env(tmp_path, monkeypatch)
    argv = ["dispatch", str(repo), "Inspect logs", "--mode", "investigate"]
    assert cli.main([*argv, "--machine", "laptop.example", "--dry-run"]) == 0
    assert "machine=laptop" in capsys.readouterr().out


@pytest.mark.usefixtures("hosts")
@pytest.mark.parametrize("flags", [[], ["--dry-run"]])
@pytest.mark.parametrize(
    ("machine", "mode", "task", "reason"),
    [
        (
            "legoin",
            "investigate",
            "Read handoff h-20261214-0402-fbcb.",
            "unknown offload host",
        ),
        (
            "laptop",
            "investigate",
            "Read handoff h-20261214-0402-fbcb.",
            "reads handoff",
        ),
        (
            "laptop.example",
            "investigate",
            "Read handoff h-20261214-0402-fbcb.",
            "reads handoff",
        ),
        ("laptop", "garden", "Prune merged branches.", offload_guard.GARDEN_REASON),
        ("laptop", "build", "Read ledger.jsonl for five stalls.", "run ledger"),
        (
            "laptop",
            "build",
            "Clean the stale .worktrees directory.",
            "names a .worktrees checkout",
        ),
    ],
)
def test_guarded_named_dispatch_refuses_without_launching(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
    machine: str,
    mode: str,
    task: str,
    reason: str,
) -> None:
    repo = _dry_run_env(tmp_path, monkeypatch)
    scope = ["--scope=existing-module-fix"] if mode == "build" else []
    argv = ["dispatch", str(repo), task, f"--mode={mode}", f"--machine={machine}"]
    assert cli.main([*argv, *scope, *flags]) != 0
    err = capsys.readouterr().err
    assert reason in err
    if machine == "legoin":
        assert "laptop (laptop.example)" in err
        assert "reads handoff" not in err
    assert not list((divisions.state_path() / "dispatches").glob("*.json"))


@pytest.mark.usefixtures("hosts")
@pytest.mark.parametrize("flags", [[], ["--machine", "auto"]])
def test_auto_dispatch_prints_and_records_the_handoff_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
) -> None:
    repo = init_repo(tmp_path)
    calls: list[list[str]] = []
    herdr = fake_herdr(calls)
    monkeypatch.setattr(dispatch_worker, "make_runner", lambda _name: herdr)
    monkeypatch.setattr(admission, "mem_available_gib", lambda _path: 64.0)
    task = "Read handoff h-20261214-0402-fbcb."
    argv = ["dispatch", str(repo), task, "--mode", "investigate", "--kind", "claude"]
    assert cli.main([*argv, *flags]) == 0
    why = "the task reads handoff h-20261214-0402-fbcb, kept on this machine"
    out = capsys.readouterr().out
    assert f"kept local: {why}" in out
    assert "machine=local" in out
    assert any(call[:2] == ["agent", "start"] for call in calls)
    assert all(call[:1] != ["--machine"] for call in calls)
    (record,) = (divisions.state_path() / "dispatches").glob("*.json")
    data = json.loads(record.read_text(encoding="utf-8"))
    assert data["machine"] == "local"
    assert data["keep_local_reason"] == why
