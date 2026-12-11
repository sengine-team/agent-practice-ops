"""Tests for hook session binding, paused-session guards, and state safety."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, cast

import pytest
from _hook_helpers import (
    HOUR,
    MINUTE,
    T,
    bash,
    denied,
    edit,
    isolate_hook_state,
    kinds,
    new_run,
    post_bash,
    pre,
    run_ids,
    send,
    session_of,
)
from agent_ops import paths
from agent_ops.declare import describe
from agent_ops.runs import VERSION, load_run, load_session, locked_run, locked_session

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return isolate_hook_state(tmp_path, monkeypatch)


@pytest.fixture
def cwd(tmp_path: Path) -> Path:
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


# ------------------------------------------------------------------------ C1


@pytest.mark.parametrize("tool", ["Monitor", "ScheduleWakeup", "CronCreate"])
def test_paused_undeclared_session_cannot_adopt_a_loop_run(
    cwd: Path, tool: str
) -> None:
    """probe_loop.py: a held session's loop tool call must not adopt a run."""
    assert bash("U", cwd, T, "make build", "ok") == ""
    assert denied(edit("U", cwd, T + 121 * MINUTE))
    assert session_of("U")[1] is not None
    assert denied(pre("U", cwd, T + 122 * MINUTE, tool, {"command": "sleep 1"}))
    assert denied(edit("U", cwd, T + 123 * MINUTE))
    run_id, reason = session_of("U")
    assert run_id is None
    assert reason is not None
    assert run_ids() == []


def test_owner_prompt_lifts_the_pause_and_then_a_loop_may_adopt(cwd: Path) -> None:
    assert bash("U", cwd, T, "make build", "ok") == ""
    assert denied(edit("U", cwd, T + 121 * MINUTE))
    _ = send("UserPromptSubmit", "U", cwd, T + 122 * MINUTE, prompt="carry on")
    assert pre("U", cwd, T + 123 * MINUTE, "Monitor", {"command": "x"}) == ""
    run_id, reason = session_of("U")
    assert reason is None
    assert run_id is not None


# ------------------------------------------------------------------------ C2


def test_comment_naming_agent_ops_start_cannot_rebind_a_paused_session(
    cwd: Path,
) -> None:
    """probe_rebind.py: a read allowed while paused must not hop runs."""
    r1 = new_run("8h work")
    r2 = new_run("8h other")
    with locked_session("A") as s:
        s.run_id = r1.id
        s.paused_reason = "No progress for 45 minutes."
    with locked_run(r1.id) as r:
        assert r is not None
        r.sessions.append("A")
        r.status = "paused"
    write = {"file_path": str(cwd / "x.py"), "content": "x"}
    assert denied(pre("A", cwd, T + 10, "Write", write))
    cmd = f"cat {paths.events_file()} # agent-ops start"
    assert pre("A", cwd, T + 20, "Bash", {"command": cmd}) == ""
    out = json.dumps({"kind": "declare", "run": r2.id})
    _ = post_bash("A", cwd, T + 21, cmd, out)
    assert session_of("A") == (r1.id, "No progress for 45 minutes.")
    assert denied(pre("A", cwd, T + 30, "Write", write))
    saved = load_run(r1.id)
    assert saved is not None
    assert saved.status == "paused"
    assert "rebind" not in kinds()


def test_paused_session_running_a_real_start_is_not_rebound(cwd: Path) -> None:
    r1 = new_run("8h work")
    with locked_session("A") as s:
        s.run_id = r1.id
        s.paused_reason = "No progress for 45 minutes."
    r2 = new_run("8h other", now=T + 20)
    _ = post_bash("A", cwd, T + 21, "agent-ops start 8h other", describe(r2))
    assert session_of("A")[0] == r1.id


@pytest.mark.parametrize(
    "command",
    [
        "echo agent-ops start",
        "agent-ops status",
        "cat notes # agent-ops start",
        "not-agent-ops start 8h job",
        "agent-ops start 8h job; true",
    ],
)
def test_only_a_real_start_command_binds(cwd: Path, command: str) -> None:
    run = new_run(now=T)
    _ = post_bash("B", cwd, T + 5, command, describe(run))
    assert session_of("B")[0] is None


def test_start_binds_only_from_the_first_output_line(cwd: Path) -> None:
    run = new_run(now=T)
    printed = f"warning: something\n{describe(run)}\n"
    _ = post_bash("B", cwd, T + 5, "agent-ops start 8h job", printed)
    assert session_of("B")[0] is None
    _ = post_bash("B", cwd, T + 6, "agent-ops start 8h job", describe(run))
    assert session_of("B")[0] == run.id


def test_start_binds_only_a_fresh_run_with_no_sessions(cwd: Path) -> None:
    old = new_run(now=T)
    _ = post_bash("B", cwd, T + 61, "/x/scripts/agent-ops start 8h", describe(old))
    assert session_of("B")[0] is None
    taken = new_run(now=T + 100)
    with locked_run(taken.id) as r:
        assert r is not None
        r.sessions.append("someone")
    _ = post_bash("B", cwd, T + 101, "agent-ops start 8h", describe(taken))
    assert session_of("B")[0] is None


# ------------------------------------------------------------------------ C3


def goal_db(tmp_path: Path, thread: str, created: float) -> None:
    home = tmp_path / "codex"
    home.mkdir(exist_ok=True)
    con = sqlite3.connect(home / "goals_1.sqlite")
    con.execute(
        "create table if not exists thread_goals"
        "(thread_id text, status text, created_at_ms integer)"
    )
    con.execute(
        "insert into thread_goals values (?, 'active', ?)",
        (thread, int(created * 1000)),
    )
    con.commit()
    con.close()


def codex_bash(cwd: Path, now: float) -> str:
    return pre("C", cwd, now, "Bash", {"command": "make build"}, host="codex")


def test_codex_goal_older_than_12h_is_not_adopted(tmp_path: Path, cwd: Path) -> None:
    goal_db(tmp_path, "C", T - 13 * HOUR)
    assert codex_bash(cwd, T) == ""
    assert session_of("C")[0] is None
    assert run_ids() == []
    assert codex_bash(cwd, T + 16 * MINUTE) == ""


def test_ended_codex_goal_is_not_adopted_again(tmp_path: Path, cwd: Path) -> None:
    goal_db(tmp_path, "C", T - HOUR)
    assert codex_bash(cwd, T) == ""
    first = session_of("C")[0]
    assert first is not None
    with locked_run(first) as r:
        assert r is not None
        r.status = "ended"
    assert denied(codex_bash(cwd, T + 60))
    _ = send(
        "UserPromptSubmit",
        "C",
        cwd,
        T + 120,
        host="codex",
        prompt="please keep going",
        turn_id="t2",
    )
    assert codex_bash(cwd, T + 125) == ""
    assert session_of("C")[0] is None
    assert run_ids() == [first]


# ------------------------------------------------------------------------ I5


def test_session_bound_to_a_vanished_run_detaches_without_a_phantom(
    cwd: Path,
) -> None:
    gone = "r-20260101-0000-abcd"
    with locked_session("V") as s:
        s.run_id = gone
    assert edit("V", cwd, T) == ""
    assert session_of("V")[0] is None
    assert not (paths.run_dir(gone) / "run.json").exists()
    assert "state-reset" in kinds()


def test_corrupt_run_record_is_never_replaced_by_a_zero_limit_run(
    cwd: Path,
) -> None:
    run = new_run()
    record = paths.run_dir(run.id) / "run.json"
    record.write_text("{not json")
    env = {"AGENT_RUNS_RUN_ID": run.id}
    assert pre("V", cwd, T + 1, "Bash", {"command": "ls"}, environ=env) == ""
    assert record.read_text() == "{not json"
    assert session_of("V")[0] is None


def test_newer_run_record_is_left_alone(cwd: Path) -> None:
    run = new_run()
    record = paths.run_dir(run.id) / "run.json"
    data = cast("dict[str, object]", json.loads(record.read_text()))
    data["version"] = VERSION + 1
    record.write_text(json.dumps(data))
    with locked_run(run.id) as saved:
        assert saved is None
    with locked_session("V") as s:
        s.run_id = run.id
    assert pre("V", cwd, T + 1, "Bash", {"command": "ls"}) == ""
    assert json.loads(record.read_text())["version"] == VERSION + 1


def test_newer_session_record_is_left_alone() -> None:
    path = paths.session_file("V")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": VERSION + 1, "agents": 5}))
    with locked_session("V") as s:
        s.agents = 1
    assert json.loads(path.read_text()) == {"version": VERSION + 1, "agents": 5}


# ------------------------------------------------------------------------ M3


def test_binding_to_a_run_resets_wrap_blocks(cwd: Path) -> None:
    with locked_session("M") as s:
        s.wrap_blocks = 2
    run = new_run()
    env = {"AGENT_RUNS_RUN_ID": run.id}
    assert pre("M", cwd, T + 1, "Bash", {"command": "ls"}, environ=env) == ""
    state = load_session("M")
    assert state is not None
    assert (state.run_id, state.wrap_blocks) == (run.id, 0)
