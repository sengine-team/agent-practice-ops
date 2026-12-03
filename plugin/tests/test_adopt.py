"""Tests for adopting existing long runs from their markers."""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest
from agent_runs.adopt import coordinator_deadline, detect_markers
from agent_runs.declare import parse_short
from agent_runs.runs import create_run, locked_run, remember_marker

if TYPE_CHECKING:
    from pathlib import Path

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 23, 1, 0, tzinfo=NY).timestamp()
DEADLINE = datetime(2026, 11, 23, 8, 0, tzinfo=NY).timestamp()
HOUR = 3600


def status_file(coord: Path, name: str, modified: float) -> Path:
    coord.mkdir(exist_ok=True)
    path = coord / name
    path.write_text("{}")
    os.utime(path, (modified, modified))
    return path


def contract(root: Path, name: str, deadline: str) -> None:
    folder = root / ".superpowers" / "overnight" / name
    folder.mkdir(parents=True)
    (folder / "contract.md").write_text(
        "# Contract\n\n"
        f"Start and deadline: 2026-11-22 22:25 EST to {deadline} EST (America/New_York).\n"
    )


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    (tmp_path / "repo" / "sub").mkdir()
    return tmp_path / "repo"


def test_overnight_contract_adopted_with_its_deadline(repo: Path) -> None:
    contract(repo, "a", "2026-11-23 08:00")
    run = detect_markers(str(repo / "sub"), "s", "claude", None, now=NOW)
    assert run is not None
    assert run.source == "overnight"
    assert run.deadline == DEADLINE
    assert run.hours == pytest.approx(7.0)
    assert run.max_agents == 420


def test_overnight_ignores_passed_and_takes_latest(repo: Path) -> None:
    contract(repo, "old", "2026-11-22 23:00")
    assert detect_markers(str(repo), "s", "claude", None, now=NOW) is None
    contract(repo, "mid", "2026-11-23 06:00")
    contract(repo, "late", "2026-11-23 08:00")
    run = detect_markers(str(repo), "s", "claude", None, now=NOW)
    assert run is not None
    assert run.deadline == DEADLINE


def test_scheduled_wakeup_adopts_12h(tmp_path: Path) -> None:
    for tool in ("ScheduleWakeup", "Monitor", "CronCreate"):
        run = detect_markers(str(tmp_path), "s", "claude", tool, now=NOW)
        assert run is not None
        assert run.source == "loop"
        assert run.deadline == NOW + 12 * HOUR
    assert detect_markers(str(tmp_path), "s", "claude", "Bash", now=NOW) is None
    assert detect_markers(str(tmp_path), "s", "claude", None, now=NOW) is None


def goal_db(home: Path, thread: str, status: str, created_ms: int) -> None:
    home.mkdir(exist_ok=True)
    con = sqlite3.connect(home / "goals_1.sqlite")
    con.execute(
        "create table thread_goals (thread_id text, status text, created_at_ms integer)"
    )
    con.execute(
        "insert into thread_goals values (?, ?, ?)", (thread, status, created_ms)
    )
    con.commit()
    con.close()


def test_codex_active_goal_adopted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert detect_markers(str(tmp_path), "t1", "codex", None, now=NOW) is None  # no db
    started = int((NOW - 2 * HOUR) * 1000)
    goal_db(home, "t1", "active", started)
    run = detect_markers(str(tmp_path), "t1", "codex", None, now=NOW)
    assert run is not None
    assert run.source == "codex-goal"
    assert run.deadline == started / 1000 + 12 * HOUR
    assert run.marker == f"codex:t1:{started}"
    assert detect_markers(str(tmp_path), "other", "codex", None, now=NOW) is None
    assert detect_markers(str(tmp_path), "t1", "claude", None, now=NOW) is None


def test_codex_db_without_table_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    sqlite3.connect(tmp_path / "goals_1.sqlite").close()
    assert detect_markers(str(tmp_path), "t1", "codex", None, now=NOW) is None


def test_coord_status_found_walking_up(repo: Path) -> None:
    status_file(repo / ".coord", "w1-status.json", NOW - HOUR)
    run = detect_markers(str(repo / "sub"), "s", "claude", None, now=NOW)
    assert run is not None
    assert run.source == "coordinator"
    assert run.deadline == NOW - HOUR + 12 * HOUR


def test_coord_status_found_from_worker_worktree(repo: Path, tmp_path: Path) -> None:
    status_file(repo / ".coord", "w1-status.json", NOW - HOUR)
    worktree = tmp_path / "elsewhere" / "w1"
    (worktree / "deep").mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {repo}/.git/worktrees/w1\n")
    run = detect_markers(str(worktree / "deep"), "s", "claude", None, now=NOW)
    assert run is not None
    assert run.source == "coordinator"


def test_no_marker_is_none(repo: Path) -> None:
    assert detect_markers(str(repo), "s", "claude", "Bash", now=NOW) is None


def test_coord_found_walking_up_without_repo(tmp_path: Path) -> None:
    status_file(tmp_path / ".coord", "w-status.json", NOW - HOUR)
    deep = tmp_path / "a" / "b"
    deep.mkdir(parents=True)
    run = detect_markers(str(deep), "s", "claude", None, now=NOW)
    assert run is not None
    assert run.source == "coordinator"


def test_locked_codex_db_is_no_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    goal_db(home, "t1", "active", 1_700_000_000_000)
    writer = sqlite3.connect(home / "goals_1.sqlite", isolation_level=None)
    writer.execute("pragma journal_mode=delete")
    writer.execute("begin exclusive")
    try:
        started = time.monotonic()
        assert detect_markers(str(tmp_path), "t1", "codex", None, now=NOW) is None
        assert time.monotonic() - started < 1.0
    finally:
        writer.close()


def test_codex_goal_active_for_13h_is_not_adopted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    goal_db(home, "t1", "active", int((NOW - 13 * HOUR) * 1000))
    assert detect_markers(str(tmp_path), "t1", "codex", None, now=NOW) is None


def end_adopted(run_marker: str, run_id: str) -> None:
    with locked_run(run_id) as run:
        assert run is not None
        run.status = "ended"
    remember_marker(run_marker, run_id)


def test_ended_marker_is_not_adopted_again(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    goal_db(home, "t1", "active", int((NOW - HOUR) * 1000))
    contract(repo, "a", "2026-11-23 08:00")
    status_file(repo / ".coord", "w1-status.json", NOW - HOUR)
    seen: list[str] = []
    for _ in range(3):
        run = detect_markers(str(repo / "sub"), "t1", "codex", None, now=NOW)
        assert run is not None
        seen.append(run.source)
        create_run(run)
        end_adopted(run.marker, run.id)
    assert seen == ["overnight", "codex-goal", "coordinator"]
    assert detect_markers(str(repo / "sub"), "t1", "codex", None, now=NOW) is None
    # A loop tool call is not a marker that can be spent; each wake renews it.
    loop = detect_markers(str(repo), "t1", "codex", "ScheduleWakeup", now=NOW)
    assert loop is not None
    assert loop.marker == ""


def test_live_marker_is_adopted_again(repo: Path) -> None:
    contract(repo, "a", "2026-11-23 08:00")
    run = detect_markers(str(repo), "s", "claude", None, now=NOW)
    assert run is not None
    create_run(run)
    remember_marker(run.marker, run.id)
    again = detect_markers(str(repo), "s2", "claude", None, now=NOW)
    assert again is not None
    assert again.marker == run.marker


def test_coord_new_session_adopted_with_status_file_deadline(repo: Path) -> None:
    status = status_file(repo / ".coord", "w1-status.json", NOW - 2 * HOUR)
    run = detect_markers(str(repo), "s1", "claude", None, now=NOW)
    assert run is not None
    assert run.deadline == NOW - 2 * HOUR + 12 * HOUR
    assert run.marker == f"coord:{status}:s1"


def test_coord_status_file_13h_old_is_not_adopted(repo: Path) -> None:
    status_file(repo / ".coord", "w1-status.json", NOW - 13 * HOUR)
    assert detect_markers(str(repo), "s1", "claude", None, now=NOW) is None


def test_coord_ended_session_does_not_rejoin_but_new_session_does(
    repo: Path,
) -> None:
    status = status_file(repo / ".coord", "w1-status.json", NOW - HOUR)
    first = detect_markers(str(repo), "s1", "claude", None, now=NOW)
    assert first is not None
    create_run(first)
    end_adopted(first.marker, first.id)
    status_file(repo / ".coord", "w1-status.json", NOW)
    assert detect_markers(str(repo), "s1", "claude", None, now=NOW) is None
    other = detect_markers(str(repo), "s2", "claude", None, now=NOW)
    assert other is not None
    assert other.marker == f"coord:{status}:s2"


def test_coordinator_deadline_needs_a_status_file_name(tmp_path: Path) -> None:
    notes = tmp_path / "notes.json"
    notes.write_text("{}")
    os.utime(notes, (NOW, NOW))
    other = parse_short("8h goal", NOW)
    other.source = "coordinator"
    other.marker = f"coord:{notes}:s1"
    assert coordinator_deadline(other) is None
    status = tmp_path / "x-status.json"
    status.write_text("{}")
    os.utime(status, (NOW, NOW))
    worker = parse_short("8h goal", NOW)
    worker.source = "coordinator"
    worker.marker = f"coord:{status}:s1"
    assert coordinator_deadline(worker) == NOW + 12 * HOUR
