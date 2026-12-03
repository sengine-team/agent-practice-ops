"""Regression tests for the final whole-branch review, driven through the hook.

The first two tests are the reviewer's probe scripts (``probe_loop.py`` and
``probe_rebind.py``) turned into tests.
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, cast

import pytest
from agent_runs import hook, paths
from agent_runs.declare import Run, describe, parse_short
from agent_runs.runs import (
    VERSION,
    create_run,
    load_run,
    load_session,
    locked_run,
    locked_session,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

    from agent_runs.hosts import Host

T = 1_800_000_000.0
MINUTE = 60.0
HOUR = 3600.0


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr(hook, "progress_stamp", lambda _run, _repos: (0.0, ""))
    config = tmp_path / "config" / "agent-runs" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('mode = "enforce"\n')
    return tmp_path / "state"


@pytest.fixture
def cwd(tmp_path: Path) -> Path:
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


def send(
    name: str,
    session: str,
    cwd: Path,
    now: float,
    *,
    host: Host = "claude",
    environ: Mapping[str, str] | None = None,
    **fields: object,
) -> str:
    payload: dict[str, object] = {
        "session_id": session,
        "cwd": str(cwd),
        "prompt_id": "p",
        **fields,
    }
    return hook.handle(
        host, name, payload, environ=environ or {}, now=now, runner=lambda _c: None
    )


def pre(
    session: str,
    cwd: Path,
    now: float,
    tool: str,
    tool_input: Mapping[str, object],
    *,
    host: Host = "claude",
    environ: Mapping[str, str] | None = None,
) -> str:
    return send(
        "PreToolUse",
        session,
        cwd,
        now,
        host=host,
        environ=environ,
        tool_name=tool,
        tool_input=dict(tool_input),
    )


def post_bash(
    session: str, cwd: Path, now: float, command: str, stdout: str, **fields: object
) -> str:
    return send(
        "PostToolUse",
        session,
        cwd,
        now,
        tool_name="Bash",
        tool_input={"command": command},
        tool_response={"stdout": stdout, "stderr": ""},
        **fields,
    )


def bash(session: str, cwd: Path, now: float, command: str, stdout: str) -> str:
    """A whole shell call: its PreToolUse reply, after the PostToolUse ran."""
    reply = pre(session, cwd, now, "Bash", {"command": command})
    if not reply:
        _ = post_bash(session, cwd, now + 1, command, stdout)
    return reply


def edit(
    session: str, cwd: Path, now: float, *, environ: Mapping[str, str] | None = None
) -> str:
    target = {"file_path": str(cwd / "a.py")}
    return pre(session, cwd, now, "Edit", target, environ=environ)


def denied(reply: str) -> bool:
    return reply != ""


def kinds() -> list[str]:
    path = paths.events_file()
    if not path.exists():
        return []
    return [str(json.loads(line)["kind"]) for line in path.read_text().splitlines()]


def run_ids() -> list[str]:
    root = paths.state_dir() / "runs"
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def new_run(text: str = "8h job", now: float = T) -> Run:
    run = parse_short(text, now)
    create_run(run)
    return run


def session_of(session_id: str) -> tuple[str | None, str | None]:
    state = load_session(session_id)
    assert state is not None
    return state.run_id, state.paused_reason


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


def test_comment_naming_agent_runs_start_cannot_rebind_a_paused_session(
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
    cmd = f"cat {paths.events_file()} # agent-runs start"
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
    _ = post_bash("A", cwd, T + 21, "agent-runs start 8h other", describe(r2))
    assert session_of("A")[0] == r1.id


@pytest.mark.parametrize(
    "command",
    [
        "echo agent-runs start",
        "agent-runs status",
        "cat notes # agent-runs start",
        "not-agent-runs start 8h job",
        "agent-runs start 8h job; true",
    ],
)
def test_only_a_real_start_command_binds(cwd: Path, command: str) -> None:
    run = new_run(now=T)
    _ = post_bash("B", cwd, T + 5, command, describe(run))
    assert session_of("B")[0] is None


def test_start_binds_only_from_the_first_output_line(cwd: Path) -> None:
    run = new_run(now=T)
    printed = f"warning: something\n{describe(run)}\n"
    _ = post_bash("B", cwd, T + 5, "agent-runs start 8h job", printed)
    assert session_of("B")[0] is None
    _ = post_bash("B", cwd, T + 6, "agent-runs start 8h job", describe(run))
    assert session_of("B")[0] == run.id


def test_start_binds_only_a_fresh_run_with_no_sessions(cwd: Path) -> None:
    old = new_run(now=T)
    _ = post_bash("B", cwd, T + 61, "/x/scripts/agent-runs start 8h", describe(old))
    assert session_of("B")[0] is None
    taken = new_run(now=T + 100)
    with locked_run(taken.id) as r:
        assert r is not None
        r.sessions.append("someone")
    _ = post_bash("B", cwd, T + 101, "agent-runs start 8h", describe(taken))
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


# ------------------------------------------------------------------------ I2


def test_adopted_loop_alternating_check_and_wakeup_never_pauses(cwd: Path) -> None:
    """A /loop that checks, then schedules its next wake, for 3 hours."""
    for n in range(10):
        now = T + n * 20 * MINUTE
        if n:
            _ = send("UserPromptSubmit", "L", cwd, now, prompt="/loop check the PR")
        assert bash("L", cwd, now + 1, "gh pr checks 12", "pending") == ""
        assert pre("L", cwd, now + 3, "ScheduleWakeup", {"delaySeconds": 1200}) == ""
        _ = send(
            "PostToolUse",
            "L",
            cwd,
            now + 4,
            tool_name="ScheduleWakeup",
            tool_input={"delaySeconds": 1200},
            tool_response={"ok": True},
        )
        _ = send("Stop", "L", cwd, now + 5)
    run_id, reason = session_of("L")
    assert reason is None
    assert run_id is not None
    saved = load_run(run_id)
    assert saved is not None
    assert (saved.source, saved.status) == ("loop", "running")


def test_polling_with_changing_output_does_not_pause(cwd: Path) -> None:
    for n in range(8):
        reply = bash("P", cwd, T + n * 60, "gh pr checks 12", f"pending {n}")
        assert reply == ""
    assert session_of("P")[1] is None


def test_same_call_with_same_output_four_times_pauses(cwd: Path) -> None:
    for n in range(4):
        assert bash("P", cwd, T + n * 60, "gh pr checks 12", "pending") == ""
    assert session_of("P")[1] == "The same call ran 4 times in a row."
    assert denied(bash("P", cwd, T + 300, "gh pr checks 12", "pending"))


def test_parallel_subagents_running_one_diff_do_not_pause(cwd: Path) -> None:
    for n in range(4):
        command = "git diff master...HEAD"
        assert pre("S", cwd, T + n, "Bash", {"command": command}) == ""
        _ = post_bash("S", cwd, T + n + 0.5, command, "same diff", agent_id=f"a{n}")
    assert session_of("S")[1] is None


# ------------------------------------------------------------------------ I3


@pytest.mark.parametrize(
    ("command", "allowed"),
    [
        ("git add a.py b.py", True),
        ("git add -A", True),
        ("git commit -m 'last work'", True),
        ('git commit -am "wip: finish"', True),
        ("git commit -m x && git push", False),
        ("git add . ; rm -rf x", False),
        ("git push", False),
        ("git commit -m $(rm x)", False),
        ("make build", False),
    ],
)
def test_wrapping_up_may_still_commit(cwd: Path, command: str, allowed: bool) -> None:
    run = new_run("1h job")
    env = {"AGENT_RUNS_RUN_ID": run.id}
    assert pre("W", cwd, T + 10, "Bash", {"command": "ls"}, environ=env) == ""
    reply = pre("W", cwd, T + HOUR + 5, "Bash", {"command": command}, environ=env)
    saved = load_run(run.id)
    assert saved is not None
    assert saved.status == "wrapping-up"
    assert (reply == "") is allowed
    assert denied(edit("W", cwd, T + HOUR + 6, environ=env))


# ------------------------------------------------------------------------ I4


def test_system_started_turns_do_not_count_as_turns_without_tools(cwd: Path) -> None:
    run = new_run()
    env = {"AGENT_RUNS_RUN_ID": run.id}
    assert pre("N", cwd, T + 1, "Bash", {"command": "ls"}, environ=env) == ""
    _ = send("Stop", "N", cwd, T + 2, environ=env)
    for n, text in enumerate(
        ["<task-notification>done</task-notification>", "<agent-message>hi"] * 3
    ):
        now = T + 10 + n * 10
        _ = send("UserPromptSubmit", "N", cwd, now, environ=env, prompt=text)
        assert send("Stop", "N", cwd, now + 1, environ=env) == ""
    state = load_session("N")
    assert state is not None
    assert state.paused_reason is None
    assert state.turns_without_tool == 0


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
