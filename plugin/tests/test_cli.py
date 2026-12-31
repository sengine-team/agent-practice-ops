"""Tests for the ``agent-ops`` command."""

from __future__ import annotations

import argparse
import ast
import importlib
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from agent_ops import cli, hook, paths
from agent_ops.adopt import DEFAULT_HOURS
from agent_ops.declare import describe, make_run, parse_short
from agent_ops.runs import (
    claim_pending,
    create_run,
    load_run,
    locked_session,
    log_event,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

FIXTURES = Path(__file__).parent / "fixtures"
SHIM = Path(__file__).parents[1] / "scripts" / "agent-ops"
NOW = 1_800_000_000.0
CLAUDE = "00000000-0000-4000-8000-000000000001"
PENDING_LINE = "Bound when this session's next tool call runs."


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(hook, "progress_stamp", lambda _run, _repos: (0.0, ""))
    return tmp_path / "state"


def run_cli(
    capsys: pytest.CaptureFixture[str], *args: str, now: float = NOW, cwd: str = "/w"
) -> tuple[int, list[str], str]:
    code = cli.main(list(args), now=now, cwd=cwd)
    out, err = capsys.readouterr()
    return code, out.splitlines(), err


def kinds() -> list[str]:
    path = paths.events_file()
    if not path.exists():
        return []
    return [str(json.loads(line)["kind"]) for line in path.read_text().splitlines()]


def paused_run(*sessions: str) -> str:
    run = parse_short("8h fix the cache", NOW)
    run.status = "paused"
    run.sessions = list(sessions)
    create_run(run)
    for session_id in sessions:
        with locked_session(session_id) as session:
            session.run_id = run.id
            session.paused_reason = "No progress for 45 minutes."
            session.recent_calls = {"": ["Bash:abc"] * 4}
    return run.id


# ---------------------------------------------------------------------- start


def _run_id_from(line: str) -> str:
    match = re.search(r"\b(r-\d{8}-\d{4}-[0-9a-f]{4})\b", line)
    assert match is not None, line
    return match.group(1)


def test_start_prints_describe_and_pending(capsys: pytest.CaptureFixture[str]) -> None:
    code, lines, _ = run_cli(capsys, "start", "till 6am", "finish phase 4")
    assert code == 0
    run_id = _run_id_from(lines[0])
    run = load_run(run_id)
    assert run is not None
    assert lines[0] == describe(run)
    assert lines[1] == PENDING_LINE
    assert run.title == "finish phase 4"
    assert run.goal == "finish phase 4"
    assert run.source == "declared"
    assert run.status == "running"
    # A brand-new session in the same cwd may claim it, within the window.
    assert claim_pending("fresh-session", "/w", NOW + 5) == run_id
    assert "declare" in kinds()


def test_start_without_goal_keeps_it_empty(capsys: pytest.CaptureFixture[str]) -> None:
    code, lines, _ = run_cli(capsys, "start", "overnight")
    assert code == 0
    run = load_run(_run_id_from(lines[0]))
    assert run is not None
    assert run.goal == ""
    assert run.title == "Untitled run"


def test_start_output_binds_the_calling_session(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = cast(
        "dict[str, object]",
        json.loads((FIXTURES / "claude-post-bash.json").read_text()),
    )
    payload = cast("dict[str, object]", data["payload"])
    payload.pop("agent_id", None)
    payload.pop("agent_type", None)
    payload["cwd"] = str(tmp_path)
    pre = dict(payload, hook_event_name="PreToolUse")
    pre.pop("tool_response", None)
    command = '/plugin/scripts/agent-ops start 5h "the refactor"'
    pre["tool_input"] = {"command": command}
    _ = hook.handle("claude", "PreToolUse", pre, environ={}, now=NOW)
    code, lines, _ = run_cli(capsys, "start", "5h", "the refactor", cwd=str(tmp_path))
    assert code == 0
    payload["tool_input"] = {"command": command}
    payload["tool_response"] = {"stdout": "\n".join(lines) + "\n", "stderr": ""}
    _ = hook.handle("claude", "PostToolUse", payload, environ={}, now=NOW + 1)
    run_id = _run_id_from(lines[0])
    with locked_session(CLAUDE) as session:
        assert session.run_id == run_id


def test_start_rejects_an_unreadable_length(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, lines, err = run_cli(capsys, "start", "soon", "do things")
    assert code == 2
    assert lines == []
    assert "agent-ops start 8h" in err
    assert not (paths.state_dir() / "runs").exists()


# --------------------------------------------------------------------- resume


def test_resume_clears_pause(capsys: pytest.CaptureFixture[str]) -> None:
    run_id = paused_run("s-one", "s-two")
    code, lines, _ = run_cli(capsys, "resume", run_id, now=NOW + 3600)
    assert code == 0
    assert lines[0] == f"Run {run_id} resumed."
    run = load_run(run_id)
    assert run is not None
    assert run.status == "running"
    for session_id in ("s-one", "s-two"):
        with locked_session(session_id) as session:
            assert session.paused_reason is None
            assert session.last_owner_prompt == NOW + 3600  # stuck clock restarts
            assert session.recent_calls == {}
    assert kinds().count("resume") == 1


def test_resume_a_running_run_changes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = parse_short("8h job", NOW)
    create_run(run)
    code, lines, _ = run_cli(capsys, "resume", run.id)
    assert code == 0
    assert lines == [f"Run {run.id} is already running."]
    assert "resume" not in kinds()


def test_resume_refuses_an_ended_run(capsys: pytest.CaptureFixture[str]) -> None:
    run = parse_short("8h job", NOW)
    run.status = "ended"
    create_run(run)
    code, _, err = run_cli(capsys, "resume", run.id)
    assert code == 1
    assert "ended" in err
    saved = load_run(run.id)
    assert saved is not None
    assert saved.status == "ended"


def test_resume_a_paused_undeclared_session(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with locked_session("lonely") as session:
        session.paused_reason = "No owner prompt for 120 minutes."
    code, lines, _ = run_cli(capsys, "resume", "lonely")
    assert code == 0
    assert lines == ["Session lonely resumed."]
    with locked_session("lonely") as session:
        assert session.paused_reason is None


def test_resume_by_session_id_resumes_its_paused_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_id = paused_run("s-one", "s-two")
    code, lines, _ = run_cli(capsys, "resume", "s-one", now=NOW + 60)
    assert code == 0
    assert lines == [f"Run {run_id} resumed."]
    run = load_run(run_id)
    assert run is not None
    assert run.status == "running"
    for session_id in ("s-one", "s-two"):
        with locked_session(session_id) as session:
            assert session.paused_reason is None
    assert kinds().count("resume") == 1


def test_resume_by_session_id_reports_a_running_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = parse_short("8h job", NOW)
    run.sessions = ["s-one"]
    create_run(run)
    with locked_session("s-one") as session:
        session.run_id = run.id
    code, lines, _ = run_cli(capsys, "resume", "s-one")
    assert code == 0
    assert lines == [f"Session s-one is in run {run.id}, which is running."]


def test_resume_by_session_id_reports_an_ended_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = parse_short("8h job", NOW)
    run.sessions = ["s-one"]
    run.status = "ended"
    create_run(run)
    with locked_session("s-one") as session:
        session.run_id = run.id
    code, lines, err = run_cli(capsys, "resume", "s-one")
    assert code == 1
    assert lines == []
    assert f"Run {run.id} has ended" in err
    assert "detached until the owner's next prompt or a new agent-ops start" in err
    with locked_session("s-one") as session:
        assert session.run_id == run.id


def test_resume_unknown_id_fails(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_cli(capsys, "resume", "r-20260101-0000-abcd")
    assert code == 1
    assert "No run or session" in err
    assert not paths.session_file("r-20260101-0000-abcd").exists()


# ------------------------------------------------------------------------ end


def test_end_marks_the_run_ended(capsys: pytest.CaptureFixture[str]) -> None:
    run_id = paused_run("s-one")
    code, lines, _ = run_cli(capsys, "end", run_id)
    assert code == 0
    assert lines[0] == f"Run {run_id} ended."
    run = load_run(run_id)
    assert run is not None
    assert run.status == "ended"
    assert kinds().count("end") == 1


def test_end_unknown_run_fails(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_cli(capsys, "end", "r-20260101-0000-abcd")
    assert code == 1
    assert "No run" in err


# ---------------------------------------------------------------- list/status


def test_list_shows_adopted_runs(capsys: pytest.CaptureFixture[str]) -> None:
    older = parse_short("8h declared job", NOW - 7200)
    create_run(older)
    adopted = make_run(
        goal="overnight contract",
        hours=DEFAULT_HOURS,
        deadline=NOW + DEFAULT_HOURS * 3600,
        now=NOW,
        source="overnight",
    )
    adopted.status = "paused"
    create_run(adopted)
    code, lines, _ = run_cli(capsys, "list")
    assert code == 0
    assert len(lines) == 2
    assert lines[0].startswith(f"overnight contract ({adopted.id})")
    assert "paused [overnight]" in lines[0]
    assert lines[1].startswith(f"declared job ({older.id})")
    assert "running" in lines[1]


def test_list_with_no_runs(capsys: pytest.CaptureFixture[str]) -> None:
    code, lines, _ = run_cli(capsys, "list")
    assert code == 0
    assert lines == ["No runs."]


def test_status_of_one_run(capsys: pytest.CaptureFixture[str]) -> None:
    run_id = paused_run("s-one")
    code, lines, _ = run_cli(capsys, "status", run_id)
    assert code == 0
    run = load_run(run_id)
    assert run is not None
    assert lines[0] == describe(run)
    text = "\n".join(lines)
    assert "Status: paused" in text
    assert "No progress for 45 minutes." in text
    assert run.report in text


def test_status_without_id_shows_live_runs_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    live = parse_short("8h live", NOW)
    create_run(live)
    done = parse_short("8h done", NOW + 60)
    done.status = "ended"
    create_run(done)
    code, lines, _ = run_cli(capsys, "status")
    assert code == 0
    text = "\n".join(lines)
    assert live.id in text
    assert done.id not in text


def test_status_without_live_runs(capsys: pytest.CaptureFixture[str]) -> None:
    code, lines, _ = run_cli(capsys, "status")
    assert code == 0
    assert lines == ["No running or paused runs."]


# --------------------------------------------------------------------- events


def test_events_since_a_duration(capsys: pytest.CaptureFixture[str]) -> None:
    path = paths.events_file()
    path.parent.mkdir(parents=True)
    old = json.dumps({"ts": NOW - 7200, "kind": "old"})
    new = json.dumps({"ts": NOW - 600, "kind": "new"})
    _ = path.write_text(f"{old}\n{new}\n")
    code, lines, _ = run_cli(capsys, "events", "--since", "1h", "--raw")
    assert code == 0
    assert lines == [new]


def test_events_since_an_iso_time(capsys: pytest.CaptureFixture[str]) -> None:
    log_event("first")
    code, lines, _ = run_cli(
        capsys, "events", "--since", "2000-01-01T00:00:00", "--raw"
    )
    assert code == 0
    assert [json.loads(line)["kind"] for line in lines] == ["first"]


def test_events_rejects_a_bad_since(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_cli(capsys, "events", "--since", "yesterday")
    assert code == 2
    assert "--since" in err


def test_events_with_no_log(capsys: pytest.CaptureFixture[str]) -> None:
    code, lines, _ = run_cli(capsys, "events")
    assert code == 0
    assert lines == []


# ----------------------------------------------------------------------- shim


def test_shim_is_executable_and_readable_by_others() -> None:
    mode = stat.S_IMODE(SHIM.stat().st_mode)
    assert mode == 0o755


def test_shim_runs_the_command(state: Path) -> None:
    env = dict(os.environ, XDG_STATE_HOME=str(state))
    done = subprocess.run(
        [sys.executable, str(SHIM), "list"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == "No runs.\n"


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        (["--help"], 0, "usage: agent-ops"),
        (["dashboard", "tui", "--help"], 0, "--url"),
        (["dashboard", "tui"], 1, "requires curses"),
    ],
)
def test_cli_without_curses(args: list[str], code: int, message: str) -> None:
    program = (
        "import runpy, sys; sys.modules['_curses'] = None; "
        "sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name='__main__')"
    )
    result = subprocess.run(
        [sys.executable, "-c", program, str(SHIM), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == code
    assert message in result.stdout + result.stderr
    assert "Traceback" not in result.stderr


def test_every_registered_subcommand_imports_cleanly() -> None:
    parser = cli._parser()
    subparsers = [
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    ]
    assert len(subparsers) == 1
    registered = set(subparsers[0].choices)
    assert registered == set(cli._COMMANDS) | {"events"}
    source = Path(cli.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if not node.module.startswith("agent_ops"):
                continue
            mod = importlib.import_module(node.module)
            for alias in node.names:
                if hasattr(mod, alias.name):
                    continue
                _ = importlib.import_module(f"{node.module}.{alias.name}")
