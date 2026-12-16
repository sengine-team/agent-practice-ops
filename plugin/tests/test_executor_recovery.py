from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean,
    cli,
    dispatch_worktree,
    divisions,
    executor_recovery,
)
from agent_ops.commands import CommandResult
from agent_ops.executor_error_screen import fingerprint
from agent_ops.executor_panes import stale_errors

if TYPE_CHECKING:
    from collections.abc import Sequence

_BANNER = "> ⚠ agent executor error: generating and executing: A response attempt was discarded due to a generation error"
_EXHAUSTED = "Output retries exhausted after 4 attempts"
_NOT_FOUND = "⚠ NOT_FOUND (code 404): Requested entity was not found."
_UNAVAILABLE = "> ⚠️ Service unavailable (code 503): Try again later."
_DIVIDER = "─" * 60
_FOOTER = "? for shortcuts     auto · Gemini 4 Neon · low"
_PANE = "w1:p1"


def _screen(*output: str, composer: str = ">") -> str:
    return "\n".join((*output, "", _DIVIDER, composer, _DIVIDER, _FOOTER))


@pytest.mark.parametrize(
    "report",
    [
        (_BANNER,),
        (_BANNER, _EXHAUSTED, "Error ID: 4acde599-2171"),
        (_DIVIDER, "Output retries exhausted after 6 attempts"),
        (_NOT_FOUND,),
        (_UNAVAILABLE, _EXHAUSTED, "Error ID: changing-id"),
    ],
)
def test_matches_only_current_executor_failure(report: tuple[str, ...]) -> None:
    assert fingerprint(_screen(*report)) == "agy-generation-error"


@pytest.mark.parametrize(
    "screen",
    [
        _screen("How can I help?"),
        _screen(_BANNER, _EXHAUSTED, "I recovered and finished the task."),
        _screen("Example error text:", _EXHAUSTED),
        _screen("⚠ agent executor error: authentication required"),
        _screen("⚠ OK (code 200): Request succeeded."),
        _screen(_NOT_FOUND, "The request has recovered."),
        _screen(_NOT_FOUND, composer="> unsent draft"),
        _screen(_BANNER, _EXHAUSTED, composer="> unsent draft"),
        _screen(_BANNER, _EXHAUSTED, composer=">\nunsent multiline draft"),
        f"{_BANNER}\n{_EXHAUSTED}\nSign in to continue",
    ],
)
def test_normal_and_unready_screens_do_not_match(screen: str) -> None:
    assert fingerprint(screen) == ""


@dataclass
class Herdr:
    name: str = "ovr-practice"
    status: str = "idle"
    workspace: str = "practice:ovr"
    terminal: str = "term-original"
    screen: str = _screen(_BANNER, _EXHAUSTED)
    send_exit: int = 0
    replaced_before_send: bool = False
    completion_seq: int | None = 1
    writes: list[tuple[str, ...]] = field(default_factory=list)
    focused_now: bool = False
    focus_during_cleanup: bool = False
    processes: list[dict[str, object]] | None = field(default_factory=list)

    def run(self, args: Sequence[str]) -> CommandResult:
        agent = {
            "name": self.name,
            "agent": "agy",
            "agent_status": self.status,
            "pane_id": _PANE,
            "terminal_id": self.terminal,
            "workspace_id": "w1",
            "interactive_ready": True,
            "completion_seq": self.completion_seq,
            "state_change_seq": self.completion_seq or 1,
            "focused": False,
        }
        reply: object
        match tuple(args):
            case ("agent", "list"):
                reply = {"agents": [agent]}
            case ("workspace", "list"):
                reply = {
                    "workspaces": [{"workspace_id": "w1", "label": self.workspace}]
                }
            case ("agent", "get", "w1:p1"):
                if self.replaced_before_send:
                    agent["terminal_id"] = "term-replacement"
                agent["focused"] = self.focused_now
                reply = {"agent": agent}
            case ("pane", "list"):
                reply = {"panes": [agent]}
            case ("tab", "list"):
                reply = {"tabs": []}
            case ("pane", "process-info", "--pane", "w1:p1"):
                reply = {"process_info": {"foreground_processes": self.processes}}
            case ("agent", "read", "w1:p1", "--source", "visible"):
                self.focused_now |= self.focus_during_cleanup
                return CommandResult(0, self.screen)
            case ("pane", "read", "w1:p1", "--source", "visible", "--lines", "18"):
                return CommandResult(0, self.screen)
            case ("agent", "prompt", _, _):
                self.writes.append(tuple(args))
                return CommandResult(self.send_exit)
            case ("pane", "close", _):
                self.writes.append(tuple(args))
                return CommandResult(0)
            case _:
                raise AssertionError(f"Unexpected Herdr command {args!r}")
        return CommandResult(0, json.dumps({"result": reply}))


@pytest.fixture
def practice(monkeypatch: pytest.MonkeyPatch) -> None:
    division = divisions.Division("agent-practice", short="practice")
    monkeypatch.setattr(divisions, "load_divisions", lambda: {division.name: division})


@pytest.mark.usefixtures("practice")
@pytest.mark.parametrize("send_exit", [0, 124])
def test_tick_backoff_survives_rescan_and_caps_attempts(
    tmp_path: Path, send_exit: int
) -> None:
    herdr = Herdr(send_exit=send_exit)
    for now, attempts in [
        (10, 1),
        (10, 1),
        (69, 1),
        (70, 2),
        (189, 2),
        (190, 3),
        (429, 3),
    ]:
        banner = _NOT_FOUND if attempts % 2 else _UNAVAILABLE
        herdr.screen = _screen(banner, _EXHAUSTED, f"Error ID: changing-{now}")
        assert executor_recovery.scan(herdr.run, tmp_path, now=now)
        assert herdr.writes == [("agent", "prompt", _PANE, "continue")] * attempts
        assert not briefs.list_briefs(state_dir=tmp_path)

    assert executor_recovery.scan(herdr.run, tmp_path, now=430)
    assert executor_recovery.scan(herdr.run, tmp_path, now=1_000)
    assert len(herdr.writes) == 3
    (blocker,) = briefs.list_briefs(state_dir=tmp_path)
    assert (blocker.division, blocker.severity) == ("agent-practice", "blocker")
    assert _PANE in blocker.title

    herdr.terminal = "term-new-session"
    assert executor_recovery.scan(herdr.run, tmp_path, now=1_001)
    assert len(herdr.writes) == 4


@pytest.mark.usefixtures("practice")
@pytest.mark.parametrize(
    "outcome",
    [
        "close",
        "missing",
        "focused",
        "refocused",
        "replaced",
        "busy",
        "unknown",
        "fresh",
    ],
)
def test_clean_closes_only_current_proven_stale_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    herdr = Herdr(
        name="ao-build-1234",
        status="working",
        workspace="practice:ao",
        screen=_screen(_NOT_FOUND),
    )
    record = dispatch_worktree.DispatchWorktree(
        "d-test",
        "agent-practice",
        str(tmp_path),
        str(tmp_path / "worktree"),
        "dispatch/d-test",
        "base",
        herdr.name,
        1,
    )
    dispatch_worktree.upsert_record(record, tmp_path)
    monkeypatch.setattr(
        clean.cleanup,
        "auto_reap_checker",
        lambda *_: (
            lambda _rec, _did, cwds: cwds,
            lambda rec, _did, _waiting: rec == record and outcome != "missing",
        ),
    )
    for now in (10, 70, 190, 430):
        assert executor_recovery.scan(herdr.run, tmp_path, now=now)
    herdr.focused_now = outcome == "focused"
    herdr.focus_during_cleanup = outcome == "refocused"
    herdr.replaced_before_send = outcome == "replaced"
    if outcome == "busy":
        herdr.processes = [{"pid": 42, "name": "pytest", "argv": ["pytest"]}]
    elif outcome == "unknown":
        herdr.processes = None
    now = 6 * 60 * 60 + 10 + (outcome != "fresh")
    result = clean.run_clean(now=now, runner=herdr.run, state_dir=tmp_path)
    assert (("pane", "close", _PANE) in herdr.writes) == (outcome == "close")
    assert any("missing completion receipt" in line for line in result.held_lines) == (
        outcome == "missing"
    )


@pytest.mark.usefixtures("practice")
def test_nonerror_screen_resets_stale_age_without_rearming_retries(
    tmp_path: Path,
) -> None:
    herdr = Herdr(screen=_screen(_NOT_FOUND))
    for now in (10, 70, 190, 430):
        assert executor_recovery.scan(herdr.run, tmp_path, now=now)
    herdr.screen = _screen("> continue")
    assert executor_recovery.scan(herdr.run, tmp_path, now=21_610)
    herdr.screen = _screen(_UNAVAILABLE)
    assert executor_recovery.scan(herdr.run, tmp_path, now=21_611)
    assert (stale_errors(tmp_path, 21_611), len(herdr.writes)) == ({}, 3)


@pytest.mark.usefixtures("practice")
@pytest.mark.parametrize("initial_completion", [1, None])
def test_only_a_completed_response_rearms_the_same_terminal(
    tmp_path: Path, initial_completion: int | None
) -> None:
    herdr = Herdr(status="done", completion_seq=initial_completion)
    assert executor_recovery.scan(herdr.run, tmp_path, now=10)
    herdr.completion_seq = 2
    herdr.screen = _screen("> continue")
    assert executor_recovery.scan(herdr.run, tmp_path, now=20)
    herdr.screen = _screen(_BANNER, _EXHAUSTED)
    assert executor_recovery.scan(herdr.run, tmp_path, now=29)
    assert len(herdr.writes) == 1

    herdr.screen = _screen(_BANNER, _EXHAUSTED, "Work has resumed.")
    assert executor_recovery.scan(herdr.run, tmp_path, now=30)
    herdr.completion_seq = 3
    herdr.screen = _screen(_BANNER, _EXHAUSTED)
    assert executor_recovery.scan(herdr.run, tmp_path, now=40)
    assert len(herdr.writes) == 2


@pytest.mark.usefixtures("practice")
@pytest.mark.parametrize(
    ("name", "workspace", "status", "replaced", "expected"),
    [
        ("oversee", "oversee", "done", False, True),
        ("ovr-practice", "practice:ovr", "working", False, False),
        ("ao-build-4f02", "practice:ao", "working", False, True),
        ("ar-5bdf-unit", "practice:ao", "idle", False, True),
        ("ao-build-4f02", "practice:ao", "blocked", False, False),
        ("ao-owner-chat-2222", "chat", "idle", False, False),
        ("ovr-practice", "practice:ovr", "idle", True, False),
    ],
)
def test_only_managed_ready_panes_receive_recovery(
    tmp_path: Path,
    name: str,
    workspace: str,
    status: str,
    replaced: bool,
    expected: bool,
) -> None:
    herdr = Herdr(name, status, workspace, replaced_before_send=replaced)
    assert executor_recovery.scan(herdr.run, tmp_path, now=10)
    assert bool(herdr.writes) is expected


@pytest.mark.usefixtures("practice")
def test_tick_command_ignores_normal_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    herdr = Herdr(screen=_screen(_BANNER, _EXHAUSTED, "Work has resumed."))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(executor_recovery, "make_runner", lambda *_a, **_kw: herdr.run)
    assert cli.main(["executor-recovery"], now=10) == 0
    assert not herdr.writes
    service = Path(__file__).parents[1] / "systemd" / "agent-ops-tick.service"
    assert "%h/.local/bin/agent-ops executor-recovery;" in service.read_text(
        encoding="utf-8"
    )
