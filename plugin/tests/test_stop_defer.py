"""Hold the end-of-turn notice while a worker waits on background work."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _hook_helpers import isolate_hook_state, send
from agent_ops import (
    briefs,
    cli,
    desk_hook,
    desk_wake,
    divisions,
    handoffs,
    stop_defer,
    stop_held,
    wake,
)
from agent_ops.commands import CommandResult
from agent_ops.stop_transcript import live_tasks

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner

NOW = 1_797_182_600.0  # 2026-12-13T17:23:20Z
STAMP = "2026-12-13T17:20:00.000Z"
ENV = {
    "AGENT_OPS_DISPATCH_ID": "d-worker",
    "AGENT_OPS_DIVISION": "sys",
    "AGENT_OPS_REPO": "machine-configuration",
    "HERDR_PANE_ID": "w:p1",
}
PLAIN_FOOTER = ">\n  ⏵⏵ bypass permissions on (shift+tab to cycle) · ← 2 agents\n"


def _result(tool_result: dict[str, object]) -> dict[str, object]:
    return {"type": "user", "timestamp": STAMP, "toolUseResult": tool_result}


def _notice(task: str, *, status: str = "completed") -> dict[str, object]:
    body = f"<task-notification>\n<task-id>{task}</task-id>\n"
    body += f"<status>{status}</status>\n" if status else "<event>10G</event>\n"
    return {
        "type": "queue-operation",
        "operation": "enqueue",
        "content": body + "</task-notification>",
    }


SHELL = _result({"backgroundTaskId": "bshell", "stdout": ""})
MONITOR = _result({"taskId": "bmon", "timeoutMs": 1_800_000, "persistent": False})
AGENT = _result({"isAsync": True, "status": "async_launched", "agentId": "areview"})


def _transcript(tmp_path: Path, *rows: dict[str, object]) -> str:
    path = tmp_path / "session.jsonl"
    _ = path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return str(path)


def _herdr(footer: str = PLAIN_FOOTER, status: str = "idle") -> Runner:
    def run(args: Sequence[str]) -> CommandResult:
        if list(args[:2]) == ["agent", "read"]:
            return CommandResult(0, footer)
        if not status:
            return CommandResult(127, "", "herdr: not found on PATH")
        if status == "gone":
            error = {"code": "pane_not_found", "message": "pane not found"}
            return CommandResult(1, json.dumps({"error": error}))
        pane = {"pane_id": args[-1], "agent_status": status}
        return CommandResult(0, json.dumps({"result": {"pane": pane}}))

    return run


def _stop(transcript: str, herdr: Runner) -> briefs.Brief | None:
    return stop_defer.on_stop({"transcript_path": transcript}, ENV, NOW, herdr)


def _held() -> list[str]:
    return [h.dispatch_id for h in stop_held.load(stop_held.hold_path())]


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param(
            (SHELL, MONITOR, _notice("bmon", status="")), id="download-monitor"
        ),
        pytest.param((AGENT,), id="background-reviewer"),
    ],
)
def test_turn_end_with_live_background_tasks_is_held(
    tmp_path: Path, rows: tuple[dict[str, object], ...]
) -> None:
    assert _stop(_transcript(tmp_path, *rows), _herdr()) is None
    assert briefs.list_briefs("sys") == []
    assert _held() == ["d-worker"]


@pytest.mark.parametrize(
    "footer",
    [
        "  ✻ Waiting for 1 background agent to finish\n>\n",
        "  1 shell, 2 monitors still running\n",
        "  1 background terminal running · /ps to view\n",
        "? for shortcuts   auto · Gemini 4 Neon · high · 1 task(s) · /tasks\n",
        "? for shortcuts   auto · Gemini 4 Neon · high · 2 task(s) · /tasks\n",
    ],
)
def test_footer_alone_holds_the_notice(tmp_path: Path, footer: str) -> None:
    assert _stop(_transcript(tmp_path), _herdr(footer)) is None
    assert briefs.list_briefs("sys") == []


def test_real_stop_with_nothing_running_files_the_notice(tmp_path: Path) -> None:
    rows = (SHELL, AGENT, _notice("bshell"), _notice("areview", status="failed"))
    notice = _stop(_transcript(tmp_path, *rows), _herdr())
    assert notice is not None
    assert notice.summary == briefs.stop_summary("d-worker")
    assert _held() == []


def test_transcript_ends_tasks_by_stop_and_monitor_expiry(tmp_path: Path) -> None:
    stopped = _result(
        {"message": "Successfully stopped task: bshell", "task_id": "bshell"}
    )
    resumed = _result({"success": True, "resumedAgentId": "areview"})
    rows = (SHELL, stopped, MONITOR, AGENT, _notice("areview"), resumed)
    path = Path(_transcript(tmp_path, *rows))
    assert live_tasks(path, NOW) == frozenset({"bmon", "areview"})
    assert live_tasks(path, NOW + 3600) == frozenset({"areview"})
    assert live_tasks(tmp_path / "missing.jsonl", NOW) == frozenset()


def test_quoted_notification_in_tool_output_does_not_end_a_task(tmp_path: Path) -> None:
    quoted = _result(
        {
            "stdout": "<task-notification><task-id>bshell</task-id><status>completed</status></task-notification>"
        }
    )
    path = _transcript(tmp_path, SHELL, quoted)
    assert live_tasks(Path(path), NOW) == frozenset({"bshell"})
    assert _stop(path, _herdr()) is None


@pytest.mark.parametrize(
    ("status", "footer", "later", "filed"),
    [
        pytest.param("idle", PLAIN_FOOTER, 600, True, id="idle-and-done"),
        pytest.param("gone", PLAIN_FOOTER, 600, True, id="pane-closed"),
        pytest.param("working", PLAIN_FOOTER, 600, False, id="new-turn-running"),
        pytest.param(
            "idle", "1 monitor still running\n", 600, False, id="still-waiting"
        ),
        pytest.param(
            "idle", "1 monitor still running\n", 7 * 3600, True, id="held-too-long"
        ),
        pytest.param("working", PLAIN_FOOTER, 7 * 3600, False, id="working-past-cap"),
        pytest.param("exited", "1 monitor still running\n", 600, True, id="exited"),
        pytest.param("", PLAIN_FOOTER, 600, True, id="herdr-down-nothing-live"),
        pytest.param("", "1 monitor still running\n", 600, False, id="herdr-down-live"),
    ],
)
def test_clean_recheck_files_only_when_background_work_ended(
    tmp_path: Path, *, status: str, footer: str, later: float, filed: bool
) -> None:
    transcript = _transcript(tmp_path, MONITOR)
    assert _stop(transcript, _herdr()) is None
    _ = (tmp_path / "session.jsonl").write_text("")
    herdr = _herdr(footer, status)
    live = stop_defer.pane_shows_background_work
    lines = stop_defer.recheck(herdr, lambda p: live(herdr, p), NOW + later)
    assert bool(briefs.list_briefs("sys")) is filed
    assert lines == (["filed held stop notice for d-worker"] if filed else [])
    assert _held() == ([] if filed else ["d-worker"])


def test_recheck_dry_run_and_manual_brief(tmp_path: Path) -> None:
    assert _stop(_transcript(tmp_path, AGENT), _herdr()) is None
    _ = (tmp_path / "session.jsonl").write_text("")
    quiet = _herdr()
    dry = stop_defer.recheck(quiet, lambda _p: False, NOW + 60, dry_run=True)
    assert dry == ["would file held stop notice for d-worker"]
    assert briefs.list_briefs("sys") == []
    assert _held() == ["d-worker"]
    _ = briefs.add_brief(
        briefs.BriefInput("sys", "Done", "Gate passed", "info", run_id="d-worker")
    )
    assert stop_defer.recheck(quiet, lambda _p: False, NOW + 120) == []
    assert [b.title for b in briefs.list_briefs("sys")] == ["Done"]
    assert _held() == []


def test_stop_hook_holds_notice_for_claude_background_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = isolate_hook_state(tmp_path, monkeypatch)
    work = tmp_path / "work"
    work.mkdir()
    transcript = _transcript(tmp_path, SHELL)
    env = {k: v for k, v in ENV.items() if k != "HERDR_PANE_ID"}
    assert send("Stop", "S", work, NOW, environ=env, transcript_path=transcript) == ""
    assert briefs.list_briefs("sys") == []
    _ = (tmp_path / "session.jsonl").write_text("")
    assert (
        send("Stop", "S", work, NOW + 5, environ=env, transcript_path=transcript) == ""
    )
    assert [b.run_id for b in briefs.list_briefs("sys")] == ["d-worker"]


def test_held_stop_restarts_the_clock_and_pane_only_hosts(tmp_path: Path) -> None:
    footer = _herdr("  1 background terminal running\n")
    assert stop_defer.on_stop({}, ENV, NOW, footer) is None
    assert stop_defer.on_stop({}, ENV, NOW + 5 * 3600, footer) is None
    assert [h.since for h in stop_held.load(stop_held.hold_path())] == [NOW + 5 * 3600]
    live = stop_defer.pane_shows_background_work
    late = NOW + 7 * 3600
    assert stop_defer.recheck(footer, lambda p: live(footer, p), late) == []
    assert _held() == ["d-worker"]


def test_transcript_reads_every_notice_form_and_skips_noise(tmp_path: Path) -> None:
    attached = {
        "type": "attachment",
        "attachment": {
            "type": "queued_command",
            "prompt": _notice("bshell")["content"],
        },
    }
    delivered = {"type": "user", "message": {"content": _notice("areview")["content"]}}
    todo = _result({"taskId": "7", "status": "in_progress"})
    side = {**_result({"backgroundTaskId": "bside"}), "isSidechain": True}
    rows = (SHELL, AGENT, MONITOR, attached, delivered, todo, side)
    path = Path(_transcript(tmp_path, *rows))
    assert live_tasks(path, NOW) == frozenset({"bmon"})
    with path.open("a") as tail:
        _ = tail.write('{"type": "user", "toolUseResult": {"backgroundTaskId"')
    assert live_tasks(path, NOW) == frozenset({"bmon"})


def test_agy_background_task_footer_holds_and_rechecks_on_done() -> None:
    busy_footer = (
        ">\n  ● [00:57:32] just ci running\n"
        "? for shortcuts   auto · Gemini 4 Neon · high · 1 task(s) · /tasks\n"
    )
    idle_footer = ">\n? for shortcuts   auto · Gemini 4 Neon · high\n"
    busy, idle = _herdr(busy_footer, "done"), _herdr(idle_footer, "done")
    live = stop_defer.pane_shows_background_work
    assert stop_defer.on_stop({}, ENV, NOW, busy) is None
    assert briefs.list_briefs("sys") == []
    assert _held() == ["d-worker"]
    assert stop_defer.recheck(busy, lambda p: live(busy, p), NOW + 60) == []
    assert briefs.list_briefs("sys") == []
    assert stop_defer.recheck(idle, lambda p: live(idle, p), NOW + 120) == [
        "filed held stop notice for d-worker"
    ]
    assert [b.run_id for b in briefs.list_briefs("sys")] == ["d-worker"]
    assert _held() == []


@pytest.mark.parametrize(
    ("visible", "busy"),
    [
        ("? for shortcuts   auto · Gemini 4 Neon · high · 1 task(s) · /tasks\n", True),
        ("auto · Gemini 4 Neon · high · 1 task(s)\n", True),
        ("? for shortcuts   auto · Gemini 4 Neon · high · 2 tasks · /tasks\n", True),
        ("? for shortcuts   auto · Gemini 4 Neon · high\n", False),
        ("? for shortcuts   auto · Gemini 4 Neon · high · 0 task(s) · /tasks\n", False),
        ("  footer shows '1 task(s)' and passed.\n", False),
        ("  Completed 1 task\n", False),
    ],
)
def test_agy_footer_background_work_matching(visible: str, busy: bool) -> None:
    assert stop_defer.shows_background_work(visible) is busy


def test_stop_brief_wakes_desk_from_hook_and_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = isolate_hook_state(tmp_path, monkeypatch)
    cfg = divisions.config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    _ = cfg.write_text('[divisions.sysadmin]\nshort = "sys"\n', encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    env = {k: v for k, v in ENV.items() if k != "HERDR_PANE_ID"}
    assert send("Stop", "S", work, NOW, environ=env, transcript_path="") == ""
    [notice] = briefs.list_briefs("sys")
    [inbox] = handoffs.list_handoffs("sysadmin", inbox=True)
    assert notice.id in inbox.message
    assert wake.pointer_mark("sysadmin").read_text(encoding="utf-8") == "ovr-sys"
    asleep: list[tuple[str, str]] = []
    monkeypatch.setattr(
        desk_wake,
        "wake_division",
        lambda t, r, **_k: asleep.append((t, r)) or "started",
    )
    monkeypatch.setattr(
        "agent_ops.message_delivery.make_runner",
        lambda *_a, **_k: lambda _argv: CommandResult(1, "", "down"),
    )
    assert cli.main(["handoff", "deliver", "--skip-messages", "--division", "sys"]) == 0
    assert ("sysadmin", "inbox") in asleep
    woken: list[tuple[str, str]] = []
    desk_hook.register(lambda target, reason: woken.append((target, reason)) or "awake")
    env2 = {**ENV, "AGENT_OPS_DISPATCH_ID": "d-worker-2"}
    assert (
        stop_defer.on_stop({}, env2, NOW, _herdr("1 monitor still running\n")) is None
    )
    assert woken == []
    assert stop_defer.recheck(_herdr(), lambda _p: False, NOW + 600) == [
        "filed held stop notice for d-worker-2"
    ]
    assert (len(woken), woken[0][0], "d-worker-2" in woken[0][1]) == (1, "sys", True)
