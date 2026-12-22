"""The garden gives Sprawl at least the stage budget the repo configures."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import garden_repos
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    import pytest


def _write(repo: Path, text: str) -> None:
    (repo / "agent-practice-sprawl.toml").write_text(text, encoding="utf-8")


def test_budget_follows_slowest_configured_stage(tmp_path: Path) -> None:
    _write(tmp_path, "[graph]\ntimeout_seconds = 300\n[reuse]\ntimeout_seconds = 120\n")
    assert garden_repos.sprawl_seconds(tmp_path) == 300.0


def test_budget_keeps_floor_without_config(tmp_path: Path) -> None:
    assert garden_repos.sprawl_seconds(tmp_path) == garden_repos.CHECK_SECONDS
    _write(tmp_path, "[graph]\ntimeout_seconds = 5\n")
    assert garden_repos.sprawl_seconds(tmp_path) == garden_repos.CHECK_SECONDS
    _write(tmp_path, "not = [toml")
    assert garden_repos.sprawl_seconds(tmp_path) == garden_repos.CHECK_SECONDS


def test_default_exec_passes_repo_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "[reuse]\ntimeout_seconds = 200\n")
    seen: list[float] = []

    def fake_runner(
        _program: str, *, seconds: float, **_kw: object
    ) -> Callable[[Sequence[str]], CommandResult]:
        seen.append(seconds)
        return lambda _args: CommandResult(0, "", "")

    monkeypatch.setattr(garden_repos, "make_runner", fake_runner)
    garden_repos.default_exec(["agent-practice-sprawl", "check"], tmp_path)
    assert seen == [200.0]


def test_repo_scan_budget_fits_unit_timeout() -> None:
    from pathlib import Path

    unit = Path(__file__).parents[1] / "systemd" / "agent-garden.service"
    line = next(
        row
        for row in unit.read_text(encoding="utf-8").splitlines()
        if row.startswith("TimeoutStartSec=")
    )
    unit_seconds = float(line.split("=", 1)[1])
    # Leave room for `agent-ops clean` and the report/notify steps.
    assert unit_seconds >= garden_repos.REPO_SCAN_SECONDS + 60


def test_garden_unit_sets_memory_max() -> None:
    from pathlib import Path

    unit = Path(__file__).parents[1] / "systemd" / "agent-garden.service"
    lines = unit.read_text(encoding="utf-8").splitlines()
    assert "MemoryMax=32G" in lines


def test_kill_group_stops_child_processes_on_timeout(tmp_path: Path) -> None:
    import os
    import time

    from agent_ops.commands import TIMED_OUT, make_runner

    pid_file = tmp_path / "child.pid"
    run = make_runner("sh", seconds=0.3)
    result = run(
        [
            "-c",
            f"sleep 30 & echo $! > {pid_file}; wait",
        ]
    )
    assert result.returncode == TIMED_OUT
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 2.0
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert not alive


def test_deadline_runner_caps_then_skips() -> None:
    from agent_ops.commands import COMMAND_TIMEOUT, TIMED_OUT, deadline_runner

    now = [0.0]
    caps: list[float] = []

    def inner(_argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        caps.append(COMMAND_TIMEOUT.get())
        return CommandResult(0, "ok", "")

    run = deadline_runner(
        inner, 100.0, label="garden repo budget", clock=lambda: now[0]
    )
    now[0] = 30.0
    assert run(["agent-practice-sprawl"], None).stdout == "ok"
    assert caps == [70.0]
    now[0] = 100.0
    skipped = run(["agent-practice-sprawl"], None)
    assert skipped.returncode == TIMED_OUT
    assert "budget" in skipped.stderr
    assert caps == [70.0]
