"""Tests for the host adapters, the hook, pausing and notification."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from agent_ops import hook, paths
from agent_ops.decide import Decision
from agent_ops.declare import Run, parse_short
from agent_ops.hosts import (
    HOSTS,
    Host,
    allowed_while_held,
    config_restore,
    deny_text,
    drain_chain,
    is_owner_prompt,
    parse,
    render,
    render_block,
    shell_paths,
    to_event,
)
from agent_ops.runs import create_run, locked_run, locked_session

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from agent_ops.hook import Status

FIXTURES = Path(__file__).parent / "fixtures"
PLUGIN = Path(__file__).parents[1]
ENTRY = PLUGIN / "hooks" / "common" / "hook.py"
NOW = 1_800_000_000.0
Payload = dict[str, object]


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(hook, "progress_stamp", lambda _run, _repos: (0.0, ""))
    return tmp_path / "state"


def enforce(tmp_path: Path) -> None:
    config = tmp_path / "config" / "agent-ops" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('mode = "enforce"\n')


def fixture(name: str, cwd: Path | None = None) -> tuple[Host, str, Payload]:
    data = cast("dict[str, object]", json.loads((FIXTURES / name).read_text()))
    host = data["host"]
    assert host in HOSTS
    payload = cast("Payload", data["payload"])
    if cwd is not None:
        payload["cwd"] = str(cwd)
    return cast("Host", host), str(data["event"]), payload


def events(kind: str | None = None) -> list[dict[str, object]]:
    path = paths.events_file()
    if not path.exists():
        return []
    found = [
        cast("dict[str, object]", json.loads(line))
        for line in path.read_text().splitlines()
    ]
    return [e for e in found if kind is None or e["kind"] == kind]


def new_run(text: str = "8h fix the cache") -> Run:
    run = parse_short(text, NOW)
    create_run(run)
    return run


class Calls:
    """A notify runner that records the commands it was given."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str]) -> None:
        self.commands.append(command)


def send(
    name: str,
    tmp_path: Path,
    *,
    run: Run | None = None,
    at: float = NOW + 1,
    runner: Calls | None = None,
    change: Callable[[Payload], None] | None = None,
) -> str:
    host, event_name, payload = fixture(name, tmp_path)
    if change is not None:
        change(payload)
    environ = {"AGENT_RUNS_RUN_ID": run.id} if run is not None else {}
    return hook.handle(
        host, event_name, payload, environ=environ, now=at, runner=runner or Calls()
    )


def set_command(command: str) -> Callable[[Payload], None]:
    def change(payload: Payload) -> None:
        tool_input = cast("dict[str, object]", payload["tool_input"])
        tool_input["command"] = command

    return change


def set_path(path: str) -> Callable[[Payload], None]:
    def change(payload: Payload) -> None:
        tool_input = cast("dict[str, object]", payload["tool_input"])
        tool_input["file_path"] = path

    return change


def main_agent(payload: Payload) -> None:
    payload.pop("agent_id", None)
    payload.pop("agent_type", None)


def bash_call(tmp_path: Path, run: Run, at: float, runner: Calls) -> str:
    """One main-agent Bash call, before and after it ran; the PreToolUse reply."""
    reply = send("claude-pre-bash.json", tmp_path, run=run, at=at, runner=runner)
    if not reply:
        _ = send(
            "claude-post-bash.json",
            tmp_path,
            run=run,
            at=at + 0.5,
            runner=runner,
            change=main_agent,
        )
    return reply


def pause_by_repeats(tmp_path: Path, run: Run, runner: Calls) -> str:
    """Four identical finished Bash calls trip ``repeat-call``; the fifth is
    denied. Return that deny reply."""
    replies = [bash_call(tmp_path, run, NOW + i, runner) for i in range(1, 6)]
    assert replies[:4] == ["", "", "", ""]
    return replies[4]


# ------------------------------------------------------------------- mapping

EXPECTED: dict[str, str | None] = {
    "claude-interactive-prompt-env.json": "owner-prompt",
    "claude-post-bash.json": "result",
    "claude-post-failure-bash.json": "result",
    "claude-post-read.json": "tool",
    "claude-pre-agent.json": "subagent",
    "claude-pre-bash.json": "tool",
    "claude-pre-monitor.json": "tool",
    "claude-pre-read.json": None,
    "claude-pre-schedule-wakeup.json": "tool",
    "claude-pre-write.json": "tool",
    "claude-print-prompt.json": "owner-prompt",
    "claude-prompt-agent-message.json": None,
    "claude-prompt-loop.json": None,
    "claude-prompt-owner.json": "owner-prompt",
    "claude-prompt-task-notification.json": None,
    "claude-prompt-walkytalky.json": None,
    "claude-session-start.json": None,
    "claude-stop.json": "turn-end",
    "claude-stop-with-cron.json": "turn-end",
    "claude-subagent-pre-bash.json": "tool",
    "claude-subagent-start.json": None,
    "codex-goal-continuation-pre-bash.json": "tool",
    "codex-post-bash-failed.json": "result",
    "codex-pre-bash.json": "tool",
    "codex-pre-spawn-agent.json": "subagent",
    "codex-pre-update-goal.json": "tool",
    "codex-prompt-owner.json": "owner-prompt",
    "codex-session-start.json": None,
    "codex-stop.json": "turn-end",
    "codex-subagent-pre-bash.json": "tool",
    "grok-post-read.json": "tool",
    "grok-post-shell-failed.json": "result",
    "grok-pre-read.json": None,
    "grok-pre-shell.json": "tool",
    "grok-pre-spawn-subagent.json": "subagent",
    "grok-pre-write.json": "tool",
    "grok-prompt-owner.json": "owner-prompt",
    "grok-session-start.json": None,
    "grok-stop.json": "turn-end",
    "grok-stop-after-block.json": "turn-end",
    "grok-stop-end-turn.json": "turn-end",
    "grok-stop-shutdown.json": None,
    "grok-subagent-pre-shell.json": "tool",
    "grok-subagent-prompt.json": None,
    "grok-subagent-start.json": None,
}


def test_each_fixture_maps() -> None:
    probed = sorted(
        p.name
        for p in FIXTURES.glob("*.json")
        if "payload" in json.loads(p.read_text())
    )
    assert probed == sorted(EXPECTED)
    for name, kind in EXPECTED.items():
        host, _, payload = fixture(name)
        event = to_event(host, payload, NOW)
        assert (event.kind if event else None) == kind, name
    read = to_event(*fixture("claude-post-read.json")[::2], NOW)
    assert read is not None
    assert (read.full_read, read.total_lines, read.is_read) == (True, 2, True)
    grok_read = to_event(*fixture("grok-post-read.json")[::2], NOW)
    assert grok_read is not None
    assert (grok_read.full_read, grok_read.total_lines) == (True, 1)
    write = to_event(*fixture("grok-pre-write.json")[::2], NOW)
    assert write is not None
    assert (write.is_write, write.path) == (
        True,
        "/srv/scratch/agent-ops-probe/repo/b.txt",
    )
    child = to_event(*fixture("claude-subagent-pre-bash.json")[::2], NOW)
    assert child is not None
    assert child.agent_id == "aa15cc0ea3a4cd732"
    grok_child = to_event(*fixture("grok-subagent-pre-shell.json")[::2], NOW)
    assert grok_child is not None
    assert grok_child.agent_id == "00000000-0000-7000-8000-000000000022"


@pytest.mark.parametrize(
    ("name", "failed", "output"),
    [
        ("claude-post-failure-bash.json", True, "Exit code 2"),
        ("claude-post-bash.json", False, "from-sub"),
        ("grok-post-shell-failed.json", True, "exit: 1"),
        ("codex-post-bash-failed.json", None, "hello"),
    ],
)
def test_gate_failure_per_host(name: str, failed: bool | None, output: str) -> None:
    host, _, payload = fixture(name)
    set_command("uv run pytest -q")(payload)
    event = to_event(host, payload, NOW)
    assert event is not None
    assert (event.kind, event.gate, event.failed) == ("gate", "pytest", failed)
    assert output in event.output_tail


def test_goal_continuation_loop_and_walkytalky_not_owner_prompts(
    tmp_path: Path,
) -> None:
    for name in (
        "claude-prompt-loop.json",
        "claude-prompt-walkytalky.json",
        "claude-prompt-agent-message.json",
        "claude-prompt-task-notification.json",
        "grok-subagent-prompt.json",
    ):
        host, _, payload = fixture(name)
        assert not is_owner_prompt(host, parse(host, payload)), name
    continuation = to_event(*fixture("codex-goal-continuation-pre-bash.json")[::2], NOW)
    assert continuation is not None
    assert continuation.kind == "tool"
    # A cron wake repeats the cron's prompt; once a Stop listed it, it is not typed.
    host, _, wake = fixture("claude-prompt-owner.json")
    wake["prompt"] = "check the nightly build"
    assert is_owner_prompt(host, parse(host, wake))
    assert not is_owner_prompt(
        host, parse(host, wake), cron_prompts=["check the nightly build"]
    )
    padded = ["  check the nightly build\n"]
    assert not is_owner_prompt(host, parse(host, wake), cron_prompts=padded)

    def with_cron(payload: Payload) -> None:
        crons = cast("list[dict[str, object]]", payload["session_crons"])
        crons[0]["prompt"] = "check the nightly build"

    send("claude-stop-with-cron.json", tmp_path, change=with_cron)
    with locked_session("00000000-0000-4000-8000-000000000001") as session:
        assert session.cron_prompts == ["check the nightly build"]
        session.paused_reason = "The run is paused."

    def typed(payload: Payload) -> None:
        payload["prompt"] = "check the nightly build"

    send("claude-prompt-owner.json", tmp_path, change=typed)
    assert events("resume") == []
    with locked_session("00000000-0000-4000-8000-000000000001") as session:
        assert session.paused_reason == "The run is paused."


def test_unknown_prompt_shape_not_owner() -> None:
    host, _, payload = fixture("claude-prompt-owner.json")
    for prompt in (None, 7, "", "   ", "<new-wrapper>hi</new-wrapper>", "[system] hi"):
        payload["prompt"] = prompt
        assert not is_owner_prompt(host, parse(host, payload)), prompt
        assert to_event(host, payload, NOW) is None
    del payload["prompt"]
    assert to_event(host, payload, NOW) is None
    for other in HOSTS:
        payload["prompt"] = "/loop again"
        assert not is_owner_prompt(other, parse(other, payload)), other
    grok_host, _, grok = fixture("grok-prompt-owner.json")
    grok["subagentType"] = "explore"
    assert not is_owner_prompt(grok_host, parse(grok_host, grok))


# ------------------------------------------------------------------ rendering


@pytest.mark.parametrize("host", HOSTS)
def test_render_golden_per_host(host: Host) -> None:
    text = deny_text("r-20261123-0900-abcd", "No progress for 45 minutes.", "/s/r.md")
    assert text == (
        "Run r-20261123-0900-abcd paused: No progress for 45 minutes. Write what you "
        "finished, what is left, and what you need to /s/r.md, then stop. "
        "The owner resumes it. Edit only that file or append with this single "
        "command. Replace the placeholder and run checks separately.\n"
        "cat >> /s/r.md <<'HANDOFF'\n[handoff]\nHANDOFF"
    )
    decision = Decision("pause", reason=text)
    for event_name, golden in (("PreToolUse", "deny"), ("Stop", "stop")):
        if host == "agy" and event_name == "Stop":
            assert render(host, decision, event_name) == ""
            continue
        data = cast(
            "dict[str, object]",
            json.loads((FIXTURES / f"{host}-render-{golden}.json").read_text()),
        )
        expected = json.dumps(data["reply"]).replace('"<reason>"', json.dumps(text))
        assert json.loads(render(host, decision, event_name)) == json.loads(expected)
    assert render(host, Decision("allow"), "PreToolUse") == ""
    assert render(host, Decision("allow"), "Stop") == ""


# -------------------------------------------------------------------- pausing


def test_pause_denies_edit_allows_report_write(tmp_path: Path) -> None:
    enforce(tmp_path)
    run = new_run()
    reply = pause_by_repeats(tmp_path, run, Calls())
    reason = deny_text(run.id, "The same call ran 4 times in a row.", run.report)
    assert json.loads(reply)["hookSpecificOutput"]["permissionDecisionReason"] == reason
    with locked_run(run.id) as saved:
        assert saved.status == "paused"
    at = NOW + 10
    edit = send("claude-pre-write.json", tmp_path, run=run, at=at)
    assert json.loads(edit)["hookSpecificOutput"]["permissionDecision"] == "deny"
    report = send(
        "claude-pre-write.json", tmp_path, run=run, at=at, change=set_path(run.report)
    )
    assert report == ""
    assert send("claude-pre-read.json", tmp_path, run=run, at=at) == ""
    cat = send(
        "claude-pre-bash.json",
        tmp_path,
        run=run,
        at=at,
        change=set_command("cat a.txt | head -5"),
    )
    assert cat == ""
    rm = send(
        "claude-pre-bash.json", tmp_path, run=run, at=at, change=set_command("rm a.txt")
    )
    assert json.loads(rm)["hookSpecificOutput"]["permissionDecision"] == "deny"
    agent = send("claude-pre-agent.json", tmp_path, run=run, at=at)
    assert json.loads(agent)["hookSpecificOutput"]["permissionDecision"] == "deny"
    with locked_session("00000000-0000-4000-8000-000000000001") as session:
        assert session.agents == 0  # a denied call is not counted


def test_pause_on_grok_denies_write_allows_report(tmp_path: Path) -> None:
    enforce(tmp_path)
    run = new_run()
    with locked_run(run.id) as saved:
        saved.status = "paused"
    write = send("grok-pre-write.json", tmp_path, run=run)
    assert json.loads(write)["decision"] == "deny"
    assert (
        send("grok-pre-write.json", tmp_path, run=run, change=set_path(run.report))
        == ""
    )
    assert send("grok-pre-read.json", tmp_path, run=run) == ""


def test_stop_after_pause_ends_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    enforce(tmp_path)
    seen: list[str] = []
    monkeypatch.setattr(hook, "ON_STOP", [lambda _e, _s, r: seen.append(r.status)])
    run = new_run()
    pause_by_repeats(tmp_path, run, Calls())
    reason = deny_text(run.id, "The same call ran 4 times in a row.", run.report)
    first = json.loads(send("claude-stop.json", tmp_path, run=run, at=NOW + 19))
    assert first == {"decision": "block", "reason": reason}  # write the report
    Path(run.report).parent.mkdir(parents=True, exist_ok=True)
    Path(run.report).write_text("done: x\n")
    os.utime(run.report, (NOW + 20, NOW + 20))
    reply = json.loads(send("claude-stop.json", tmp_path, run=run, at=NOW + 20))
    assert reply == {
        "continue": False,
        "stopReason": f"Pause report present at {run.report}. The owner can resume the run.",
    }
    assert seen == ["paused", "paused"]
    # A system wake (a finished Monitor) gets the same answer: tools denied, then stop.
    assert send("claude-prompt-task-notification.json", tmp_path, run=run) == ""
    tool = send("claude-pre-monitor.json", tmp_path, run=run, at=NOW + 30)
    assert json.loads(tool)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert json.loads(send("claude-stop.json", tmp_path, run=run, at=NOW + 31)) == reply
    with locked_run(run.id) as saved:
        assert saved.status == "paused"  # resumable by the owner, not ended


def test_wrap_up_stop_waits_for_the_report(tmp_path: Path) -> None:
    enforce(tmp_path)
    run = new_run("1h short job")
    late = run.deadline + 5
    tool = send("claude-pre-bash.json", tmp_path, run=run, at=late)
    assert json.loads(tool)["hookSpecificOutput"]["permissionDecision"] == "deny"
    blocked = json.loads(send("claude-stop.json", tmp_path, run=run, at=late + 1))
    assert blocked["decision"] == "block"
    assert run.report in blocked["reason"]
    Path(run.report).write_text("done: x\nleft: y\n")
    assert send("claude-stop.json", tmp_path, run=run, at=late + 2) == ""
    with locked_run(run.id) as saved:
        assert saved.status == "wrapping-up"


def test_wrap_up_block_gives_way_after_two_or_when_stop_hook_active(
    tmp_path: Path,
) -> None:
    enforce(tmp_path)
    run = new_run("1h short job")
    late = run.deadline + 5
    replies = [
        json.loads(send("claude-stop.json", tmp_path, run=run, at=late + i))
        for i in range(3)
    ]
    assert [r.get("decision") for r in replies[:2]] == ["block", "block"]
    assert replies[2]["continue"] is False
    assert run.report in replies[2]["stopReason"]

    def active(payload: Payload) -> None:
        payload["stop_hook_active"] = True
        payload["session_id"] = "other-session"

    first = json.loads(
        send("claude-stop.json", tmp_path, run=run, at=late + 9, change=active)
    )
    assert first["continue"] is False


def test_wrap_up_stop_on_grok_blocks_twice_then_stops(tmp_path: Path) -> None:
    enforce(tmp_path)
    run = new_run("1h short job")
    late = run.deadline + 5
    replies = [
        json.loads(send("grok-stop-end-turn.json", tmp_path, run=run, at=late + i))
        for i in range(3)
    ]
    assert [r.get("decision") for r in replies[:2]] == ["block", "block"]
    assert run.report in replies[0]["reason"]
    assert replies[2]["continue"] is False
    after = send("grok-stop-after-block.json", tmp_path, run=run, at=late + 9)
    assert json.loads(after)["continue"] is False


def test_wrap_up_stop_on_codex_blocks_twice_then_stops(tmp_path: Path) -> None:
    enforce(tmp_path)
    run = new_run("1h short job")
    late = run.deadline + 5
    replies = [
        json.loads(send("codex-stop.json", tmp_path, run=run, at=late + i))
        for i in range(3)
    ]
    assert [r.get("decision") for r in replies[:2]] == ["block", "block"]
    assert replies[2]["continue"] is False

    def active(payload: Payload) -> None:
        payload["stop_hook_active"] = True
        payload["session_id"] = "other-codex-session"

    first = json.loads(
        send("codex-stop.json", tmp_path, run=run, at=late + 9, change=active)
    )
    assert first["continue"] is False


@pytest.mark.parametrize("host", HOSTS)
def test_render_block_per_host(host: Host) -> None:
    reply = json.loads(render_block(host, "why"))
    expected = "continue" if host == "agy" else "block"
    assert reply == {"decision": expected, "reason": "why"}


@pytest.mark.parametrize(
    "name", ["claude-stop.json", "codex-stop.json", "grok-stop-end-turn.json"]
)
def test_pause_at_end_of_turn_blocks_once_for_the_report(
    tmp_path: Path, name: str
) -> None:
    enforce(tmp_path)
    run = new_run()
    with locked_run(run.id) as saved:
        saved.status = "paused"
    text = deny_text(run.id, "The run is paused.", run.report)
    assert json.loads(send(name, tmp_path, run=run, at=NOW + 5)) == {
        "decision": "block",
        "reason": text,
    }
    assert json.loads(send(name, tmp_path, run=run, at=NOW + 6)) == {
        "continue": False,
        "stopReason": text,
    }


def test_pause_stop_hook_active_stops_without_blocking(tmp_path: Path) -> None:
    enforce(tmp_path)
    run = new_run()
    with locked_run(run.id) as saved:
        saved.status = "paused"

    def active(payload: Payload) -> None:
        payload["stop_hook_active"] = True

    held = send("claude-stop.json", tmp_path, run=run, at=NOW + 5, change=active)
    assert json.loads(held)["continue"] is False


def test_paused_grok_blocks_once_then_stops_when_stop_hook_active(
    tmp_path: Path,
) -> None:
    enforce(tmp_path)
    run = new_run()
    with locked_run(run.id) as saved:
        saved.status = "paused"
    first = json.loads(send("grok-stop-end-turn.json", tmp_path, run=run, at=NOW + 5))
    assert first["decision"] == "block"
    assert run.report in first["reason"]
    after = send("grok-stop-after-block.json", tmp_path, run=run, at=NOW + 6)
    assert json.loads(after)["continue"] is False


def test_grok_stop_hook_active_stops_even_with_no_block_recorded(
    tmp_path: Path,
) -> None:
    enforce(tmp_path)
    run = new_run()
    with locked_run(run.id) as saved:
        saved.status = "paused"
    held = send("grok-stop-after-block.json", tmp_path, run=run, at=NOW + 5)
    assert json.loads(held)["continue"] is False


@pytest.mark.parametrize("status", ["paused", "wrapping-up"])
def test_grok_shutdown_stop_is_never_blocked(tmp_path: Path, status: Status) -> None:
    enforce(tmp_path)
    run = new_run("1h short job")
    with locked_run(run.id) as saved:
        saved.status = status
    for i in range(3):
        reply = send("grok-stop-shutdown.json", tmp_path, run=run, at=run.deadline + i)
        assert reply == ""


def test_gate_failures_then_stop_lets_the_agent_write_the_report(
    tmp_path: Path,
) -> None:
    enforce(tmp_path)
    run = new_run()
    runner = Calls()

    def failing(payload: Payload) -> None:
        main_agent(payload)
        payload["tool_input"] = {"command": "pytest tests"}
        payload["error"] = "Exit code 1\nFAILED tests/test_a.py::test_x - boom"

    for i in range(3):
        _ = send(
            "claude-post-failure-bash.json",
            tmp_path,
            run=run,
            at=NOW + i,
            runner=runner,
            change=failing,
        )
    with locked_run(run.id) as saved:
        assert saved.status == "paused"
    assert len(runner.commands) == 1
    blocked = json.loads(send("claude-stop.json", tmp_path, run=run, at=NOW + 10))
    assert blocked["decision"] == "block"
    assert run.report in blocked["reason"]
    write = f"printf '%s\\n' 'finished: x' 'needed: y' > {run.report}"
    allowed = send(
        "claude-pre-bash.json",
        tmp_path,
        run=run,
        at=NOW + 11,
        change=set_command(write),
    )
    assert allowed == ""
    Path(run.report).parent.mkdir(parents=True, exist_ok=True)
    Path(run.report).write_text("finished: x\nneeded: y\n")
    after = json.loads(send("claude-stop.json", tmp_path, run=run, at=NOW + 12))
    assert after["continue"] is False
    assert run.report in after["stopReason"]


def test_entry_point_with_a_broken_plugin_exits_zero(tmp_path: Path) -> None:
    copy = tmp_path / "plugin"
    shutil.copytree(PLUGIN / "hooks", copy / "hooks")
    shutil.copytree(
        PLUGIN / "scripts",
        copy / "scripts",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (copy / "scripts" / "agent_ops" / "hook.py").write_text("def broken(:\n")
    done = subprocess.run(
        [sys.executable, str(copy / "hooks" / "common" / "hook.py"), "PreToolUse"],
        input="{}",
        capture_output=True,
        text=True,
        env={**os.environ, "AGENT_RUNS_HOOK_HOST": "claude"},
        check=False,
        timeout=30,
    )
    assert (done.returncode, done.stdout) == (0, "")
    assert "cannot load the hook" in done.stderr


def test_notify_called_once_per_pause(tmp_path: Path) -> None:
    enforce(tmp_path)
    run = new_run()
    runner = Calls()
    pause_by_repeats(tmp_path, run, runner)
    for i in range(5):
        send("claude-pre-bash.json", tmp_path, run=run, at=NOW + 10 + i, runner=runner)
    send("claude-stop.json", tmp_path, run=run, at=NOW + 20, runner=runner)
    assert len(runner.commands) == 1
    line = runner.commands[0][-1]
    assert runner.commands[0][:-1] == ["notify-send", "agent-ops"]
    assert run.id in line
    assert "The same call ran 4 times in a row." in line
    assert run.report in line
    assert len(events("pause")) == 1
    send("claude-prompt-owner.json", tmp_path, run=run, at=NOW + 30, runner=runner)
    assert len(events("resume")) == 1
    with locked_run(run.id) as saved:
        assert saved.status == "running"
    for i in range(4):
        bash_call(tmp_path, run, NOW + 40 + i, runner)
    assert len(runner.commands) == 2
    assert len(events("pause")) == 2


def enforce_deadline_rule(tmp_path: Path) -> None:
    config = tmp_path / "config" / "agent-ops" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('[rules]\ndeadline = "enforce"\n')


def test_wrap_up_and_end_by_deadline_each_log_and_notify_once(tmp_path: Path) -> None:
    enforce_deadline_rule(tmp_path)
    run = new_run()
    runner = Calls()
    late = NOW + 8 * 3600 + 1
    for i in range(3):
        send("claude-pre-bash.json", tmp_path, run=run, at=late + i, runner=runner)
    assert len(runner.commands) == 1
    assert runner.commands[0][:-1] == ["notify-send", "agent-ops"]
    line = runner.commands[0][-1]
    assert line.startswith(f"Run {run.id} is wrapping up: ")
    assert line.endswith(f"Report: {run.report}")
    (wrap,) = events("wrap-up")
    assert wrap["run"] == run.id
    assert wrap["report"] == run.report
    assert "session" in wrap
    assert "reason" in wrap
    assert events("end") == []
    over = late + 15 * 60
    for i in range(3):
        send("claude-pre-bash.json", tmp_path, run=run, at=over + i, runner=runner)
    assert len(runner.commands) == 2
    ended = runner.commands[1][-1]
    assert ended.startswith(f"Run {run.id} ended: ")
    assert ended.endswith(f"Report: {run.report}")
    (end,) = events("end")
    assert end["by"] == "deadline"
    assert end["run"] == run.id
    assert end["report"] == run.report
    assert len(events("wrap-up")) == 1
    with locked_run(run.id) as saved:
        assert saved is not None
        assert saved.status == "ended"


def test_deadline_in_observe_mode_stays_silent(tmp_path: Path) -> None:
    run = new_run()
    runner = Calls()
    far_past = NOW + 8 * 3600 + 15 * 60 + 600
    for i in range(3):
        send("claude-pre-bash.json", tmp_path, run=run, at=far_past + i, runner=runner)
    assert runner.commands == []
    assert events("wrap-up") == []
    assert events("end") == []
    with locked_run(run.id) as saved:
        assert saved is not None
        assert saved.status == "running"


def test_pause_notice_keeps_its_line_and_event(tmp_path: Path) -> None:
    enforce(tmp_path)
    run = new_run()
    runner = Calls()
    pause_by_repeats(tmp_path, run, runner)
    assert runner.commands[0][-1].startswith(f"Run {run.id} paused: ")
    (pause,) = events("pause")
    assert "by" not in pause
    assert events("wrap-up") == []
    assert events("end") == []


# --------------------------------------------------------------- entry point


def entry(
    stdin: str, env: dict[str, str], *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ENTRY), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=30,
    )


def test_crash_exits_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = {**os.environ, "AGENT_RUNS_HOOK_HOST": "claude"}
    broken = entry("{not json", env, "PreToolUse")
    assert (broken.returncode, broken.stdout) == (0, "")
    unknown = entry("{}", {**env, "AGENT_RUNS_HOOK_HOST": "gemini"}, "PreToolUse")
    assert (unknown.returncode, unknown.stdout) == (0, "")
    errors = events("hook-error")
    assert [e["type"] for e in errors] == ["JSONDecodeError", "ValueError"]

    def explode(*_args: object, **_kwargs: object) -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr(hook, "handle", explode)
    monkeypatch.setattr(
        sys, "stdin", _Stdin(json.dumps(fixture("claude-pre-bash.json")[2]))
    )
    monkeypatch.setenv("AGENT_RUNS_HOOK_HOST", "claude")
    assert hook.main(["PreToolUse"]) == 0
    assert events("hook-error")[-1]["message"] == "boom"


class _Stdin:
    def __init__(self, text: str) -> None:
        self.text = text

    def read(self) -> str:
        return self.text


def test_latency_under_500ms_without_git(tmp_path: Path) -> None:
    for i in range(300):
        with locked_session(f"old-{i:03d}") as session:
            session.agents = i
    runs = [new_run(f"{h}h job {h}") for h in range(1, 7)]
    _, _, payload = fixture("claude-pre-bash.json", tmp_path)
    env = {
        **os.environ,
        "AGENT_RUNS_HOOK_HOST": "claude",
        "AGENT_RUNS_RUN_ID": runs[0].id,
    }
    stdin = json.dumps(payload)
    assert entry(stdin, env, "PreToolUse").returncode == 0  # binds, warms the cache
    times: list[float] = []
    for i in range(7):
        payload["tool_input"] = {"command": f"echo {i}"}
        start = time.perf_counter()
        done = entry(json.dumps(payload), env, "PreToolUse")
        times.append(time.perf_counter() - start)
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert statistics.median(times) < 0.5, times


def test_latency_under_500ms_unbound_with_markers_to_check(tmp_path: Path) -> None:
    """An undeclared Codex session pays for every marker check on each call:
    the repo walk, the overnight glob, the Codex goal lookup and the .coord
    walk, with populated state."""
    for i in range(300):
        with locked_session(f"old-{i:03d}") as session:
            session.agents = i
    for h in range(1, 7):
        _ = new_run(f"{h}h job {h}")
    repo = tmp_path / "repo"
    deep = repo / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / ".superpowers" / "overnight" / "old").mkdir(parents=True)
    (repo / ".superpowers" / "overnight" / "old" / "contract.md").write_text(
        "Start and deadline: 2020-01-01 22:00 EST to 2020-01-02 07:00 EST "
        "(America/New_York).\n"
    )
    codex = tmp_path / "codex"
    codex.mkdir()
    con = sqlite3.connect(codex / "goals_1.sqlite")
    con.execute(
        "create table thread_goals(thread_id text, status text, created_at_ms integer)"
    )
    con.executemany(
        "insert into thread_goals values (?, 'active', ?)",
        [(f"thread-{i}", 1_000_000_000_000 + i) for i in range(2000)],
    )
    con.commit()
    con.close()
    _, _, payload = fixture("codex-pre-bash.json", deep)
    env = {
        **os.environ,
        "AGENT_RUNS_HOOK_HOST": "codex",
        "CODEX_HOME": str(codex),
        "HOME": str(tmp_path / "home"),
    }
    env.pop("AGENT_RUNS_RUN_ID", None)
    env.pop("AGENT_RUNS_HOURS", None)
    assert entry(json.dumps(payload), env, "PreToolUse").returncode == 0
    times: list[float] = []
    for i in range(7):
        payload["tool_input"] = {"command": f"echo {i}"}
        start = time.perf_counter()
        done = entry(json.dumps(payload), env, "PreToolUse")
        times.append(time.perf_counter() - start)
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    session_id = str(payload["session_id"])
    with locked_session(session_id) as session:
        assert session.run_id is None  # the unbound path, every time
    assert statistics.median(times) < 0.5, times


REPORT = "/srv/scratch/agent-ops-probe/state/reports/r1.md"
CODEX_REPORT_WRITE = (
    "printf '%s\\n' 'Finished: `sleep 200; echo slept` exited successfully.' "
    "'Needed: The owner must resume this run.' > " + REPORT
)


def held_shell(command: str, allow: str = REPORT) -> bool:
    call = parse(
        "codex",
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": "/srv/scratch",
        },
    )
    return allowed_while_held(call, [allow])


@pytest.mark.parametrize(
    ("command", "allowed"),
    [
        (CODEX_REPORT_WRITE, True),
        (f"echo done >> {REPORT}", True),
        (f"cat > {REPORT} <<'EOF'\nhello $(rm -rf ~) | sh; `x`\nEOF\n", True),
        (f"cat > {REPORT} <<EOF\nplain text\nEOF", False),
        (f"cat > {REPORT} <<-EOF\n\tplain\n\tEOF", False),
        (f"cat > {REPORT} <<EOF\n$(rm)\nEOF", False),
        (f"cat > {REPORT} <<EOF\n$\\\n(touch X)\nEOF", False),
        (f"cat > {REPORT} <<EOF\nEO\\\nF\ntouch X\nEOF", False),
        (f"cat > {REPORT} <<-'EOF'\n\tplain\n\tEOF", True),
        (f'cat > {REPORT} <<"EOF"\nplain $x `y` EO\\\nF\nEOF', True),
        (f"cat >> {REPORT} <<'EOF'\nmore\nEOF", True),
        (f"cat > {REPORT} <<'EOF'\nbody EO\\\nF $(x) `y`\nEOF", True),
        (f"echo hi 2> {REPORT}", False),
        (f"echo hi 2>{REPORT}", False),
        (f"echo hi 0> {REPORT}", False),
        (f"echo hi 1>{REPORT}", False),
        (f"echo hi 3> {REPORT}", False),
        (f"echo hi 2>> {REPORT}", False),
        (f"echo hi &> {REPORT}", False),
        (f"echo hi >& {REPORT}", False),
        (f"echo hi >| {REPORT}", False),
        (f"echo hi <> {REPORT}", False),
        (f"cat < x > {REPORT}", False),
        (f"cat {REPORT} > {REPORT}", False),
        (f"cat /dev/zero > {REPORT}", False),
        (f"cat secret > {REPORT}", False),
        (f"cat > {REPORT}", False),
        (f"echo -e hi > {REPORT}", False),
        (f"echo -ne hi > {REPORT}", False),
        (f"echo -n hi > {REPORT}", True),
        (f"echo $HOME > {REPORT}", False),
        (f'echo "$HOME" > {REPORT}', False),
        (f"echo `id` > {REPORT}", False),
        (f"echo a\\ b > {REPORT}", False),
        (f"echo '$HOME `id` \\n' > {REPORT}", True),
        (f"echo * > {REPORT}", False),
        ("echo hi > ~/r1.md", False),
        ("echo hi > '~/r1.md'", False),
        ("echo hi > /srv/scratch/agent-ops-probe/state/x/../reports/r1.md", False),
        ("echo hi > ../agent-ops-probe/state/reports/r1.md", False),
        (f"cat > {REPORT} <<'EOF'\nbody\nEOF\nrm -rf ~", False),
        (f"cat > {REPORT} <<'EOF'\nbody\nEOF\nrm -rf ~\nEOF", False),
        (f"cat > {REPORT} <<'EOF'\nno terminator", False),
        (f"cat > {REPORT} | sh <<'EOF'\nx\nEOF", False),
        (f"cat > {REPORT} <<'EOF'\nx\nEOF", True),
        (CODEX_REPORT_WRITE.replace("r1.md", "other.md"), False),
        (f"printf x > {REPORT}; rm -rf ~", False),
        (f"printf x > {REPORT} && rm -rf ~", False),
        (f"printf x | tee {REPORT}", False),
        (f"tee {REPORT}", False),
        (f"printf x > {REPORT} > /etc/passwd", False),
        (f"printf $(rm) > {REPORT}", False),
        (f"printf '%s' \"`rm`\" > {REPORT}", False),
        (f"rm x > {REPORT}", False),
        (f"printf x > {REPORT} extra", False),
    ],
)
def test_paused_shell_report_write(command: str, allowed: bool) -> None:
    assert held_shell(command) is allowed


def test_paused_shell_report_write_refuses_symlinks_and_tilde(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    report = real / "r.md"
    assert held_shell(f"echo hi > {report}", allow=str(report)) is True
    link = tmp_path / "link.md"
    link.symlink_to(real / "elsewhere.md")
    assert held_shell(f"echo hi > {link}", allow=str(link)) is False
    alias = tmp_path / "alias"
    alias.symlink_to(real)
    assert held_shell(f"echo hi > {alias}/other.md", allow=str(report)) is False
    assert held_shell(f"echo hi > {alias}/r.md", allow=str(report)) is True
    home = tmp_path / "home"
    home.mkdir()
    assert held_shell("echo hi > ~/r.md", allow=str(home / "r.md")) is False


def test_paused_shell_report_write_to_another_path_is_denied() -> None:
    assert held_shell(CODEX_REPORT_WRITE, allow="/srv/scratch/else.md") is False


@pytest.mark.parametrize("name", ["claude-stop.json", "codex-stop.json"])
def test_stop_on_an_ended_run_never_blocks(tmp_path: Path, name: str) -> None:
    enforce(tmp_path)
    run = new_run()
    assert send(name, tmp_path, run=run, at=NOW + 1) == ""  # binds the session
    with locked_run(run.id) as saved:
        saved.status = "ended"
    for i in range(3):
        reply = json.loads(send(name, tmp_path, run=run, at=NOW + 5 + i))
        assert reply["continue"] is False
        assert "decision" not in reply


def test_pause_blocked_resets_on_a_new_pause_and_on_owner_resume(
    tmp_path: Path,
) -> None:
    enforce(tmp_path)
    run = new_run()
    session_id = "00000000-0000-4000-8000-000000000001"
    pause_by_repeats(tmp_path, run, Calls())
    first = json.loads(send("claude-stop.json", tmp_path, run=run, at=NOW + 20))
    assert first["decision"] == "block"
    with locked_session(session_id) as session:
        assert session.pause_blocked is True
    # The owner's prompt resumes the run and clears the flag.
    assert send("claude-prompt-owner.json", tmp_path, run=run, at=NOW + 30) == ""
    with locked_session(session_id) as session:
        assert session.pause_blocked is False
    # A new pause starts with a fresh block.
    with locked_session(session_id) as session:
        session.pause_blocked = True
        session.paused_reason = None
    again = [bash_call(tmp_path, run, NOW + 40 + i, Calls()) for i in range(1, 6)]
    assert again[-1] != ""  # paused again by the repeat rule
    with locked_session(session_id) as session:
        assert session.pause_blocked is False
    second = json.loads(send("claude-stop.json", tmp_path, run=run, at=NOW + 60))
    assert second["decision"] == "block"


def test_agy_parse_and_render() -> None:
    from agent_ops.hosts import write_paths

    pre = parse(
        "agy",
        {
            "conversationId": "conv-agy-1",
            "hookEventName": "PreToolUse",
            "cwd": "/repo",
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "git status"},
            },
        },
    )
    assert pre.session_id == "conv-agy-1"
    assert pre.is_shell
    assert pre.command == "git status"

    write = parse(
        "agy",
        {
            "conversationId": "conv-agy-1",
            "hookEventName": "PreToolUse",
            "cwd": "/repo",
            "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/a.py"}},
        },
    )
    assert write_paths(write) == ("/repo/src/a.py",)

    prompt1 = parse(
        "agy",
        {
            "conversationId": "conv-agy-1",
            "hookEventName": "PreInvocation",
            "invocationNum": 1,
            "lastUserInput": "please continue",
        },
    )
    assert prompt1.name == "UserPromptSubmit"
    assert prompt1.prompt == "please continue"

    stop = parse(
        "agy",
        {
            "conversationId": "conv-agy-1",
            "hookEventName": "Stop",
            "terminationReason": "NO_TOOL_CALL",
            "continuationActive": True,
        },
    )
    assert stop.stop_hook_active is True
    assert stop.stop_reason == "NO_TOOL_CALL"

    assert json.loads(
        render("agy", Decision("pause", reason="stuck"), "PreToolUse")
    ) == {
        "decision": "deny",
        "reason": "stuck",
    }
    assert json.loads(render_block("agy", "write report")) == {
        "decision": "continue",
        "reason": "write report",
    }
    assert render("agy", Decision("pause", reason="stuck"), "Stop") == ""


@pytest.mark.parametrize(
    ("command", "path"),
    [
        ("cd 'a b' && cmd --config=checks/lint.toml", "a b/checks/lint.toml"),
        ("git -C pkg add justfile", "pkg/justfile"),
        ("bash -c 'command>settings.toml'", "settings.toml"),
        ("command --file 'rules/with space.toml'", "rules/with space.toml"),
    ],
)
def test_guard_finds_literal_shell_paths(command: str, path: str) -> None:
    assert path in shell_paths(command)


def test_config_restore_accepts_only_the_recorded_base_and_dirty_paths() -> None:
    dirty = ["pkg/ruff.toml", "justfile"]
    assert config_restore("git checkout HEAD -- justfile", "HEAD", dirty)
    assert config_restore(
        "git restore --worktree --staged --source=HEAD -- pkg/ruff.toml", "HEAD", dirty
    )
    assert not config_restore("git checkout other -- justfile", "HEAD", dirty)
    assert not config_restore("git checkout HEAD -- ruff.toml", "HEAD", dirty)
    assert not config_restore("git checkout HEAD -- justfile && true", "HEAD", dirty)


def test_drain_chain_rejects_banned_git_options() -> None:
    assert drain_chain("git status && agent-ops release", may_save=False)
    assert not drain_chain("git status -C /tmp", may_save=True)
    assert not drain_chain("git diff --output=/tmp/out", may_save=True)


def test_pause_suggests_a_single_accepted_handoff_write(tmp_path: Path) -> None:
    report = str(tmp_path / "owner's report.md")
    text = deny_text("run", "Owner requested pause", report)
    command = text.split("\n", 1)[1].replace("[handoff]", "Done\nRemaining\nNeeds")
    assert held_shell(command, report)
    assert not held_shell(command + "\ntail -3 other", report)
    assert not held_shell("set -eu\n" + command, report)
    assert not held_shell(command, str(tmp_path / "other.md"))
