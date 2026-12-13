"""Run cleanups on the machine they clean: garden and host-local tasks stay local."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import init_repo
from agent_ops import cli, dispatch_offload, dispatch_worker, offload, offload_guard

if TYPE_CHECKING:
    from pathlib import Path

_HOSTS = """\
[offload_policy]
default_machine = "auto"

[[offload]]
name = "legion"
enabled = true
ssh_host = "legion.example"
herdr_machine = "legion-herdr"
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
def hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "config" / "agent-practice"
    folder.mkdir(parents=True)
    _ = (folder / "host.toml").write_text(_HOSTS, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return folder / "host.toml"


@pytest.mark.usefixtures("hosts")
def test_garden_stays_local_unless_a_host_is_named() -> None:
    job = ("Prune merged branches.", "garden", None)
    for asked in ("", "auto", "offload"):
        machine, why = dispatch_offload.launch_machine(asked, False, job)
        assert (machine, why) == ("local", offload_guard.GARDEN_REASON)
    assert dispatch_offload.launch_machine("local", False, job) == ("local", "")
    assert dispatch_offload.launch_machine("legion", False, job) == ("legion", "")
    build = ("Prune merged branches.", "build", None)
    assert dispatch_offload.launch_machine("", False, build) == ("auto", "")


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
            "Tidy /home/ntw/Work/omarchy-cheatsheet.",
            "/home/ntw/Work/omarchy-cheatsheet",
        ),
        ("Clear ~/Work/scratch.", "~/Work/scratch"),
        ("Remove /run/media/ntw/BACKUP/old.", "/run/media/ntw"),
        ("Check the bar in gui-sandbox.", "gui-sandbox"),
        ("Take a screenshot of the panel.", "screenshot"),
        ("Confirm the live panes recover.", "live panes"),
        ("Read journalctl for the timer.", "journalctl"),
        ("Run ./install.sh after the merge.", "install.sh"),
        ("Reinstall agent-ops and test it.", "Reinstall"),
        ("Finish with just install.", "just install"),
        ("uv tool install the CLI.", "uv tool install"),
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
    ],
)
def test_portable_tasks_may_leave(task: str) -> None:
    assert offload_guard.main_only_reason(task, "build", ROOTS) == ""


def test_named_host_garden_cleans_that_hosts_own_checkouts() -> None:
    own = (
        "Remove /home/ntw/Work/app/.worktrees/dispatch-d-20261213-2224-abbc "
        "and run/r-20261213-1608-3815/* there."
    )
    assert offload_guard.main_only_reason(own, "garden", ROOTS, own_host=True) == ""
    assert offload_guard.keep_local("legion", own, "garden") == "legion"
    for main_only in (
        "Prune .worktrees, then push master.",
        "Read handoff h-20261213-2233-0d91 and prune .worktrees.",
        "Copy /main/state/plans/a.md, then prune .worktrees.",
        "Prune .worktrees and restart it with pkexec.",
    ):
        why = offload_guard.main_only_reason(main_only, "garden", ROOTS, own_host=True)
        assert why, main_only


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
    assert cli.main([*base, "--mode", "garden", "--machine", "legion"]) == 0
    out = capsys.readouterr().out
    assert "machine=legion" in out
    assert "kept local" not in out
    shot = ["dispatch", str(repo), "Take a screenshot of the bar.", "--dry-run"]
    assert cli.main([*shot, "--mode", "investigate"]) == 0
    out = capsys.readouterr().out
    assert "kept local: the task needs a live check (screenshot)" in out
