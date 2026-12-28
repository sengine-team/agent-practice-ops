"""Hold the end-of-turn notice while a worker waits on background work."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _hook_helpers import isolate_hook_state, send
from agent_ops import (
    briefs,
    cli_parallel,
    desk_hook,
    dispatch_worktree,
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
    "AGENT_OPS_REPO": "sample-config",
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


def test_stop_brief_logs_without_waking_desk_from_hook_and_recheck(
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
    assert "Dispatched worker ended a turn" in notice.title
    assert handoffs.list_handoffs("sysadmin", inbox=True) == []
    assert not wake.pointer_mark("sysadmin").exists()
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
    assert woken == []
    assert len(briefs.list_briefs("sys")) == 2


def test_passive_no_wake_and_actionable_wake_briefs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = isolate_hook_state(tmp_path, monkeypatch)
    loaded = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    woken: list[tuple[str, str]] = []
    desk_hook.register(lambda target, reason: woken.append((target, reason)) or "awake")

    sha = "a" * 40
    passive = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "status update",
            "Routine note",
            "info",
            "agent-practice-ops",
        ),
        now=NOW,
    )
    assert not passive.wakes_desk
    assert briefs.wake_brief(passive) == ""
    assert briefs.wake_brief(passive, state_dir=tmp_path / "other", force=True) == ""
    assert woken == []

    routine = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "gate: pass fix",
            f"CI green\ncommit: {sha}",
            "info",
            "agent-practice-ops",
            "d-pass",
        ),
        now=NOW,
    )
    assert not routine.wakes_desk
    history = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "Investigation complete",
            "Root cause recorded.",
            "info",
            "agent-practice-ops",
            "d-hist",
            work="history",
        ),
        now=NOW,
    )
    assert not history.wakes_desk
    assert woken == []

    for sev, title, msg, rid in (
        ("decision", "sprawl grant needed", "Need grant", "d-dec"),
        ("blocker", "gate: fail ci", "Tests failed", "d-fail"),
        ("info", "gate: pass held", f"commit: {sha}\nhold: owner-review", "d-held"),
    ):
        _ = briefs.add_brief(
            briefs.BriefInput("agent-practice", title, msg, sev, "repo", rid),
            now=NOW + 1,
        )
    _ = handoffs.add_handoff(
        handoffs.HandoffInput("agent-practice", "Follow-up", "Actionable"),
        now=NOW + 2,
    )
    assert [reason.split(":", 1)[-1].strip() for _, reason in woken[:3]] == [
        "sprawl grant needed",
        "gate: fail ci",
        "gate: pass held",
    ]
    assert woken[3][1].startswith("handoff ")
    assert briefs.wake_brief(passive, force=True) == "awake"
    assert woken[4:] == [(passive.division, passive.wake_reason())]


def test_tick_wakes_for_a_pending_dispatch_but_not_a_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = isolate_hook_state(tmp_path, monkeypatch)
    merged = dispatch_worktree.IntegrateResult(
        "d-clean", "merged", "dispatch/d-clean", str(tmp_path / "repo"), division="ap"
    )
    pending = dispatch_worktree.IntegrateResult(
        "d-hold",
        "pending",
        "dispatch/d-hold",
        str(tmp_path / "repo"),
        brief_id="receipt-missing",
        detail="missing receipt",
        division="ap",
    )
    # A pass that names no commit never merges by itself; an ordinary wait does.
    unnamed = replace(
        pending,
        dispatch_id="d-bare",
        branch="dispatch/d-bare",
        brief_id="b-7",
        detail="gate brief b-7 records no commit SHA",
    )
    waiting = replace(
        unnamed, dispatch_id="d-wait", detail="waiting for worker gate brief"
    )
    monkeypatch.setattr(
        cli_parallel,
        "integrate_completed",
        lambda: [merged, pending, unnamed, waiting],
    )
    monkeypatch.setattr("agent_ops.offload_return_collect.collect", list)
    monkeypatch.setattr("agent_ops.dispatch_queue.reconcile_preemptions", list)
    noticed: list[list[tuple[str, str, str]]] = []
    monkeypatch.setattr(
        "agent_ops.desk_cli.notify_outcomes",
        lambda items: noticed.append(list(items)),
    )
    assert cli_parallel.cmd_tick_dispatches() == 0
    assert noticed == [
        [
            (
                "ap",
                "dispatch-integrate:d-hold:pending:receipt-missing",
                "Dispatch d-hold pending on `dispatch/d-hold` (receipt-missing): missing receipt",
            ),
            (
                "ap",
                "dispatch-integrate:d-bare:pending:b-7",
                "Dispatch d-bare pending on `dispatch/d-bare` (b-7): "
                "gate brief b-7 records no commit SHA",
            ),
        ]
    ]


@pytest.mark.parametrize(
    ("title", "summary", "work", "run_id", "wakes"),
    [
        ("gate: pass install", "Live on the desktop. No commit.", "", "d-1", False),
        ("Receipt filed", "Archived the branch.", "history", "d-1", False),
        ("Receipt filed", "Archived the branch.", "", "d-1", True),
        ("gate: pass install", "Restart the service.", "action", "d-1", True),
        ("gate: pass install", "Live.\nhold: owner-review", "", "d-1", True),
        ("gate: pass tests", "gate: fail sprawl", "", "d-1", True),
        ("Receipt filed", "gate: fail sprawl", "history", "d-1", True),
        (
            "Review: two defects found",
            "The lead asked for this answer.",
            "",
            "d-1",
            True,
        ),
        ("Status note", "Informational only.", "", "", False),
        ("Status note", "Informational only.", "history", "", False),
        ("Status note", "hold: owner-review", "", "", True),
    ],
)
def test_worker_results_and_attention_briefs_wake_desk(
    title: str, summary: str, work: str, run_id: str, wakes: bool
) -> None:
    item = briefs.Brief(
        "b-1", "ap", title, summary, "info", NOW, run_id=run_id, work=work
    )
    assert item.wakes_desk is wakes
    assert replace(item, severity="blocker").wakes_desk
    assert replace(item, severity="decision").wakes_desk


def test_tick_acknowledges_notices_about_merged_dispatches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = isolate_hook_state(tmp_path, monkeypatch)
    loaded = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    monkeypatch.setattr(cli_parallel, "integrate_completed", list)
    monkeypatch.setattr("agent_ops.offload_return_collect.collect", list)
    monkeypatch.setattr("agent_ops.dispatch_queue.reconcile_preemptions", list)
    monkeypatch.setattr("agent_ops.desk_cli.notify_outcomes", lambda _items: None)
    divisions.write_json_list(
        divisions.state_path() / "dispatch-worktrees.json",
        [
            {
                "dispatch_id": did,
                "status": status,
                "division": "agent-practice",
                "repo": "/repo",
            }
            for did, status in (("d-done", "merged"), ("d-open", "active"))
        ],
    )

    def notice(body: str) -> str:
        result = wake.wake_agent("ovr-ap", body, division="agent-practice")
        assert result.outcome == "queued"
        return result.detail

    def brief(
        title: str, severity: briefs.Severity, did: str = "d-done", work: str = ""
    ) -> str:
        item = briefs.BriefInput(
            "agent-practice",
            title,
            "Result",
            severity,
            "repo",
            did,
            notify=False,
            work=work,
        )
        reason = briefs.add_brief(item, now=NOW).wake_reason()
        return notice(f"Brief {reason.removeprefix('brief ')}")

    settled = {
        notice("Dispatch d-done merged `dispatch/d-done` into repo."),
        notice("Dispatch d-done pending on `dispatch/d-done` (receipt-missing): wait"),
        brief("gate: pass tests", "info"),
        brief("Receipt filed", "info", work="history"),
    }
    kept = {
        notice("Dispatch d-open pending on `dispatch/d-open` (receipt-missing): wait"),
        notice("Dispatch d-done-2 merged `dispatch/d-done-2` into repo."),
        notice("Owner asks about d-done"),
        notice("Dispatch d-done: please redo the install, it failed"),
        notice("Dispatch d-done merged `x` into repo.\nPlease redo the install."),
        brief("gate: pass open work", "info", "d-open"),
        brief("Review: two defects found, fix before release", "info"),
        brief("gate: pass install", "info", work="action"),
        brief("gate: fail after merge", "info"),
        brief("Installed. hold: owner-review", "info"),
        brief("Push failed", "blocker"),
        brief("Choose a name", "decision"),
    }
    assert cli_parallel.cmd_tick_dispatches() == 0
    unread = {h.id for h in handoffs.list_handoffs("agent-practice", inbox=True)}
    assert unread == kept
    for hid in settled:
        item = handoffs.find_handoff(hid)
        assert item is not None
        assert item.delivered is not None
        assert item.done is not None
