"""Tests for the short run declaration parser."""

from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING

import pytest
from agent_ops import paths
from agent_ops.declare import describe, parse_short

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 11, 23, 22, 10).timestamp()


def at(hour: int, minute: int = 0, day: int = 23) -> float:
    return datetime(2026, 11, day, hour, minute).timestamp()


def test_1h_run() -> None:
    run = parse_short("1h", NOW)
    assert run.deadline == NOW + 3600
    assert run.hours == 1
    assert run.max_agents == 60
    assert run.stuck_minutes == 45
    assert parse_short("30m", NOW).hours == 0.5


def test_8h_defaults() -> None:
    run = parse_short("8h", NOW)
    assert run.max_agents == 480
    assert run.agents_per_item == 20
    assert run.gate_runs_per_hour == 60
    assert run.status == "running"
    assert run.source == "declared"
    assert run.goal == ""
    assert run.sessions == []
    assert run.repos == []
    assert run.progress == []
    assert run.units_repo is None
    assert run.integrator_session is None
    assert run.notify == ["notify-send", "agent-ops"]
    assert run.created == NOW
    assert re.fullmatch(r"r-20261123-2210-[0-9a-f]{4}", run.id)
    assert run.report == str(paths.run_dir(run.id) / "report.md")


def test_till_6am_crosses_midnight() -> None:
    run = parse_short("till 6am", NOW)
    assert run.deadline == at(6, day=24)
    assert run.hours == pytest.approx((at(6, day=24) - NOW) / 3600)
    assert parse_short("until 06:00", NOW).deadline == at(6, day=24)
    assert parse_short("until 23:30", NOW).deadline == at(23, 30)


def test_overnight_means_0700() -> None:
    assert parse_short("overnight", NOW).deadline == at(7, day=24)
    assert parse_short("overnight", at(3)).deadline == at(7)


def test_overrides() -> None:
    run = parse_short("4h30m agents=200 stuck=1H15M per_item=5", NOW)
    assert (run.hours, run.deadline) == (4.5, NOW + 270 * 60)
    assert (run.max_agents, run.stuck_minutes, run.agents_per_item) == (200, 75, 5)
    run = parse_short(
        "2h stuck=1h max_agents=7 agents_per_item=3 stuck_minutes=30", NOW
    )
    assert (run.max_agents, run.stuck_minutes, run.agents_per_item) == (7, 30, 3)
    assert parse_short("2h stuck=1h", NOW).stuck_minutes == 60


def test_goal_text_kept() -> None:
    run = parse_short("8h finish refactor phase 4 agents=100", NOW)
    assert run.goal == "finish refactor phase 4"
    assert run.max_agents == 100
    assert parse_short("overnight fix the cache", NOW).goal == "fix the cache"


def test_describe_one_line() -> None:
    run = parse_short("8h finish refactor phase 4", NOW)
    line = describe(run)
    assert "\n" not in line
    assert line == (
        f'Run "finish refactor phase 4" ({run.id}): until 06:10 (8h), '
        "up to 480 agents, pauses after 45 min without progress."
    )


@pytest.mark.parametrize(
    "text", ["", "   ", "soon", "till", "4h30", "8x", "8h agents=x", "8h bogus=1"]
)
def test_bad_input_raises_with_example(text: str) -> None:
    with pytest.raises(ValueError, match=r'agent-ops start 8h "fix the cache"'):
        parse_short(text, NOW)


def test_paths_honour_xdg_at_call_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "s"))
    assert paths.config_file() == tmp_path / "c" / "agent-ops" / "config.toml"
    assert paths.state_dir() == tmp_path / "s" / "agent-ops"
    assert paths.run_dir("r1") == tmp_path / "s" / "agent-ops" / "runs" / "r1"
    assert paths.events_file() == tmp_path / "s" / "agent-ops" / "events.jsonl"
    assert (
        paths.session_file("x") == tmp_path / "s" / "agent-ops" / "sessions" / "x.json"
    )
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert paths.config_file() == tmp_path / ".config" / "agent-ops" / "config.toml"
    assert paths.state_dir() == tmp_path / ".local" / "state" / "agent-ops"


@pytest.mark.parametrize(
    ("text", "deadline", "goal"),
    [
        ("till 6 pm finish it", at(18, day=24), "finish it"),
        ("till 6 PM", at(18, day=24), ""),
        ("until 6 am the migration", at(6, day=24), "the migration"),
        ("till 12am", at(0, day=24), ""),
        ("till 12pm", at(12, day=24), ""),
        ("till 12 pm lunch", at(12, day=24), "lunch"),
        ("till 11:30 pm", at(23, 30), ""),
        ("till 6 the pm review", at(6, day=24), "the pm review"),
    ],
)
def test_clock_with_a_separate_am_pm(text: str, deadline: float, goal: str) -> None:
    run = parse_short(text, NOW)
    assert run.deadline == deadline
    assert run.goal == goal
