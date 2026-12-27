from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean_wait,
    cli,
    decision_queue,
    decision_records,
    decision_routes,
    decisions_cli,
    desk_cli,
    desk_close,
    desk_hook,
    desk_idle,
    desk_notices,
    desk_ready,
    desk_sleep,
    desk_sleep_receipt,
    desk_wake,
    dispatch_queue,
    dispatch_queue_store,
    dispatch_worker,
    divisions,
    handoffs,
    handoffs_deliver,
    herdr_launch,
    oversee,
    oversee_sessions,
    prompts,
    ready_work_evidence,
    relabel_match,
    wake,
)
from agent_ops.commands import TIMED_OUT, CommandResult
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

MIN = 60.0
type Divs = dict[str, divisions.Division]
CLEAN = desk_idle.DeskView(status="idle", idle_s=30 * MIN)
PROMPT = "\u276f"
EMPTY_SCREEN = f"some output\n{PROMPT} \n"


@dataclass
class FakeHerdr:
    leader: str | None = "idle"
    screen: str = EMPTY_SCREEN
    tabs: list[str] = field(default_factory=lambda: ["ap:ovr"])
    workers: list[JsonObject] = field(default_factory=list[JsonObject])
    calls: list[list[str]] = field(default_factory=list[list[str]])
    workspace: bool = True
    on_create: Callable[[], object] | None = None
    prompt_error: str = ""
    kind: str = "claude"
    pane: str = "wH2:p7"
    read_rc: int = 0
    escape_rc: int = 0
    on_escape: Callable[[FakeHerdr], object] | None = None

    def _data(self, args: Sequence[str]) -> object:
        agents: list[JsonObject] = list(self.workers)
        if self.leader is not None:
            row = {"name": "ovr-ap", "agent": self.kind, "agent_status": self.leader}
            row.update({"state_change_seq": 5, "workspace_id": "wH2"})
            row.update({"pane_id": self.pane, "interactive_ready": True})
            row["completion_seq"] = sum(
                c[:2] == ["agent", "prompt"] for c in self.calls
            )
            agents.append(JsonObject(row))
        ws = [{"workspace_id": "wA1", "label": "ap:ao"}]
        if self.workspace:
            ws.append({"workspace_id": "wH2", "label": "ap:ovr"})
        pane = {"workspace_id": "wH2", "pane_id": self.pane, "tab_id": "t7"}
        tabs = [{"tab_id": f"t{i}", "label": x} for i, x in enumerate(self.tabs)]
        fg = [{"pid": 4242}, {"pid": 4243}]
        marker = {"workspace_id": "wH2", "pane_id": "wH2:p9", "tab_id": "t9"}
        panes = [
            pane,
            {"workspace_id": "wH2", "pane_id": "wH2:sibling", "tab_id": "sibling"},
        ]
        if any(c[:2] == ["tab", "create"] for c in self.calls) or self.leader is None:
            panes.append(marker)
            if "wH2:p9" not in self.closed():
                tabs.append({"tab_id": "t9", "label": "ap:ovr-sleeping"})
        table: dict[tuple[str, ...], object] = {
            ("workspace", "list"): {"workspaces": ws},
            ("agent", "list"): {"agents": agents},
            ("pane", "list"): {
                "panes": [p for p in panes if p["pane_id"] not in self.closed()]
            },
            ("tab", "list"): {"tabs": tabs},
            ("tab", "create"): {"root_pane": marker},
            ("pane", "process-info"): {
                "process_info": {
                    "pane_id": args[-1],
                    "shell_pid": 10,
                    "foreground_process_group_id": 4242,
                    "foreground_processes": fg,
                }
            },
        }
        return table.get(tuple(args[:2]), {})

    def __call__(self, args: Sequence[str]) -> CommandResult:
        self.calls.append(list(args))
        if list(args[:2]) == ["tab", "create"] and self.on_create is not None:
            _ = self.on_create()
        if list(args[:2]) == ["agent", "read"]:
            return CommandResult(self.read_rc, self.screen)
        if list(args[:2]) == ["agent", "send-keys"] and self.on_escape is not None:
            _ = self.on_escape(self)
            return CommandResult(self.escape_rc, "")
        if list(args[:2]) == ["agent", "prompt"] and self.prompt_error:
            return CommandResult(1, "", self.prompt_error)
        return CommandResult(0, json.dumps({"result": self._data(args)}))

    def closed(self) -> list[str]:
        return [c[2] for c in self.calls if c[:2] == ["pane", "close"]]


@pytest.fixture
def divs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Divs:
    loaded = divisions.parse_divisions(
        {"agent-practice": {"short": "ap", "repos": [str(tmp_path)]}}
    )
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    for module in (desk_wake, desk_sleep_receipt):
        monkeypatch.setattr(module, "server", lambda _run: "test-server")
        monkeypatch.setattr(module, "marker_identity", lambda *_args: "10:125")
    monkeypatch.setattr(desk_wake, "ticks", lambda *_args: "125")
    monkeypatch.setattr(desk_close, "_exited", lambda *_args: True)

    def marker(_div, run, rec, _proc):
        _ = run(
            [
                "tab",
                "create",
                "--workspace",
                "wH2",
                "--label",
                "ap:ovr-sleeping",
                "--no-focus",
            ]
        )
        rec.update(tab="t9", pane="wH2:p9", marker="10:125")

    monkeypatch.setattr(desk_close, "_marker", marker)
    return loaded


def _events(kind: str) -> list[JsonObject]:
    path = Path(os.environ["XDG_STATE_HOME"]) / "agent-ops" / "events.jsonl"
    lines = path.read_text().splitlines() if path.is_file() else []
    rows = [JsonObject(json.loads(line)) for line in lines]
    return [row for row in rows if row.get("kind") == kind]


def _idle_for(seconds: float) -> None:
    now = time.time()
    oversee_sessions.record_session_start("ap:ovr", "wH2:p7", now=now - 3 * 3600)
    _ = oversee_sessions.idle_seconds(
        "ap:ovr", "idle:5", resting=True, now=now - seconds
    )


def _write_handoff() -> None:
    _ = prompts.write_prompt("handoff-ovr-ap", "Open threads: none.")


def _opts(
    *,
    wait_s: float = 0.0,
    clock: Callable[[], float] = time.time,
    pause: Callable[[float], None] = time.sleep,
    dry_run: bool = False,
    proc: Path = Path("/proc"),
) -> desk_sleep.SleepOptions:
    return desk_sleep.SleepOptions(20 * MIN, wait_s, 1.0, dry_run, clock, pause, proc)


def test_clean_idle_desk_may_sleep() -> None:
    assert desk_idle.idle_blockers(CLEAN, 20 * MIN) == []


@pytest.mark.parametrize(
    ("view", "reason"),
    [
        (replace(CLEAN, status="working"), "status working"),
        (replace(CLEAN, status="blocked"), "status blocked"),
        (replace(CLEAN, status="drafting"), "status drafting"),
        (replace(CLEAN, idle_s=19 * MIN), "idle 19m of 20m"),
        (replace(CLEAN, question="open owner question q-1"), "open owner question q-1"),
        (replace(CLEAN, question="question dialog open"), "question dialog open"),
        (replace(CLEAN, draft=True), "unsent typed input"),
        (replace(CLEAN, workers=("ao-x",)), "1 active worker(s)"),
        (replace(CLEAN, runs=("r-1",)), "1 active run(s)"),
        (replace(CLEAN, handoffs=("h-1", "h-2")), "2 undelivered handoff(s)"),
        (replace(CLEAN, inbox=("h-message-1",)), "1 unread inbox message(s)"),
    ],
)
def test_each_condition_blocks_sleep(view: desk_idle.DeskView, reason: str) -> None:
    assert desk_idle.idle_blockers(view, 20 * MIN) == [reason]


def _observe(herdr: FakeHerdr, divs: Divs) -> desk_idle.DeskView:
    snap, div = desk_idle.Herdr.read(herdr), divs["agent-practice"]
    leader = snap.leader(div, divs)
    assert leader is not None
    return desk_idle.observe(div, leader, snap, divs)


def test_observe_reads_every_condition_from_herdr_and_state(divs: Divs) -> None:
    _idle_for(30 * MIN)
    assert desk_idle.idle_blockers(_observe(FakeHerdr(), divs), 20 * MIN) == []
    assert _observe(FakeHerdr(screen=f"{PROMPT} half typed"), divs).draft
    dlg = FakeHerdr(screen="Pick one\nEnter to select · Esc to cancel")
    assert _observe(dlg, divs).question == "question dialog open"
    worker = JsonObject(name="ao-w", agent_status="working", workspace_id="wA1")
    assert _observe(FakeHerdr(workers=[worker]), divs).workers == ("ao-w",)
    item = handoffs.add_handoff(handoffs.HandoffInput("agent-practice", "T", "M"))
    assert _observe(FakeHerdr(), divs).handoffs == (item.id,)
    _ = handoffs.update_handoff(item.id, lambda h: replace(h, delivered=time.time()))
    unread = handoffs.add_handoff(
        handoffs.HandoffInput("agent-practice", "N", "hello", inbox=True)
    )
    assert _observe(FakeHerdr(), divs).inbox == (unread.id,)


def test_open_owner_question_blocks_only_when_this_desk_is_asking(divs: Divs) -> None:
    _idle_for(30 * MIN)
    path = divisions.state_path() / "decisions.json"
    waiting = {"id": "b-old", "kind": "question", "division": "agent-practice"}
    divisions.atomic_write(path, json.dumps([waiting]))
    assert _observe(FakeHerdr(), divs).question == ""
    divisions.atomic_write(path, json.dumps([{**waiting, "active": True}]))
    assert _observe(FakeHerdr(), divs).question == "open owner question b-old"


def test_idle_desk_with_handoff_sleeps_and_keeps_its_workspace(
    divs: Divs, tmp_path: Path
) -> None:
    _idle_for(30 * MIN)
    _write_handoff()
    proc = tmp_path / "proc"
    for pid, pages in ((4242, 1000), (4243, 500), (99, 7)):
        (proc / str(pid)).mkdir(parents=True)
        _ = (proc / str(pid) / "statm").write_text(f"9 {pages} 0")
    herdr, ap = FakeHerdr(), [divs["agent-practice"]]
    lines = desk_sleep.sleep_desks(ap, herdr, divs, _opts(proc=proc))
    kib = 1500 * os.sysconf("SC_PAGE_SIZE") // 1024
    create = next(c for c in herdr.calls if c[:2] == ["tab", "create"])
    assert lines == [f"slept ap:ovr ({kib // 1024} MiB freed)"]
    assert create[create.index("--label") + 1] == "ap:ovr-sleeping"
    assert "--no-focus" in create
    assert herdr.closed() == ["wH2:p7"]
    assert not any(c[:2] == ["workspace", "close"] for c in herdr.calls)
    [event] = _events("desk-sleep")
    assert (event["division"], event["rss_kib"]) == ("agent-practice", kib)
    assert desk_wake.slept_record("ovr-ap")["rss_kib"] == kib


def test_work_that_arrives_while_closing_starts_the_desk_again(divs: Divs) -> None:
    _idle_for(30 * MIN)
    _write_handoff()
    woken: list[str] = []
    desk_hook.register(lambda target, reason: woken.append(target) or "started")
    late = handoffs.HandoffInput("agent-practice", "Late", "arrived mid-close")
    herdr = FakeHerdr(on_create=lambda: handoffs.add_handoff(late))
    [line] = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, _opts())
    assert "close blocked" in line
    assert herdr.closed() == ["wH2:p9"]
    assert woken == ["agent-practice"]


@pytest.mark.parametrize(
    ("names", "dry_run", "error", "expected"),
    [
        ([], False, None, ["flush", "sleep"]),
        ([], False, OSError("disk full"), ["flush", "sleep"]),
        ([], True, None, ["sleep"]),
        (["agent-practice"], False, None, ["sleep"]),
    ],
)
def test_a_full_sleep_pass_first_delivers_owed_messages(
    divs: Divs,
    monkeypatch: pytest.MonkeyPatch,
    names: list[str],
    dry_run: bool,
    error: OSError | None,
    expected: list[str],
) -> None:
    assert divs
    order: list[str] = []

    def flush(moment: float) -> None:
        assert moment > 0
        order.append("flush")
        if error is not None:
            raise error

    def sleep(*_args: object) -> list[str]:
        order.append("sleep")
        return []

    monkeypatch.setattr(desk_cli.desk_handoffs, "flush_oversee_wake", flush)
    monkeypatch.setattr(desk_cli.desk_sleep, "sleep_desks", sleep)
    monkeypatch.setattr(desk_cli.divisions, "require_orchestrator", lambda _env: None)
    args = argparse.Namespace(
        desks_command="sleep", divisions=names, dry_run=dry_run, wait=0.0
    )
    assert desk_cli.cmd_args(args) == 0
    assert order == expected


def test_busy_desk_is_not_slept(divs: Divs) -> None:
    _idle_for(30 * MIN)
    _write_handoff()
    herdr = FakeHerdr(screen=f"{PROMPT} half typed")
    lines = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, _opts())
    assert (lines, herdr.closed()) == (["kept ap:ovr awake (unsent typed input)"], [])


def test_desk_sleeps_beside_an_owner_chat_tab(divs: Divs) -> None:
    _idle_for(30 * MIN)
    _write_handoff()
    herdr = FakeHerdr(tabs=["ap:ovr", "ap:ovr-int-chat"])
    [line] = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, _opts())
    assert line.startswith("slept ap:ovr")
    assert herdr.closed() == [herdr.pane]


def test_desk_without_note_is_asked_then_sleeps_when_it_writes_one(
    divs: Divs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "wA1")
    _idle_for(30 * MIN)
    herdr = FakeHerdr()
    clock = [time.time()]

    def pause(seconds: float) -> None:
        [prompt] = [c for c in herdr.calls if c[:2] == ["agent", "prompt"]]
        assert prompt[2] == "ovr-ap"
        assert "--division agent-practice --inbox" in prompt[3]
        clock[0] += seconds
        _write_handoff()

    opts = _opts(wait_s=30.0, clock=lambda: clock[0], pause=pause)
    lines = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, opts)
    assert lines[0].startswith("asked ap:ovr for a handoff note")
    assert lines[1] == "waiting up to 30s for handoff notes from ap:ovr"
    assert lines[2].startswith("slept ap:ovr")
    every = handoffs.list_handoffs("agent-practice", include_done=True)
    [req] = [h for h in every if h.inbox]
    assert req.message.startswith(desk_idle.SLEEP_REQUEST_MARK)
    assert req.done is not None


@pytest.mark.parametrize("error", ["", "target refused the prompt"])
def test_desk_without_a_note_stays_awake(divs: Divs, error: str) -> None:
    _idle_for(30 * MIN)
    herdr = FakeHerdr(prompt_error=error)
    start = time.time()
    clock = [start]
    opts = _opts(
        wait_s=30.0,
        clock=lambda: clock[0],
        pause=lambda s: clock.__setitem__(0, clock[0] + s),
    )
    lines = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, opts)
    [event] = _events("desk-sleep-skipped")
    if error:
        reason = f"handoff request held: herdr agent prompt failed (1): {error}"
        assert (lines, event["reason"], clock[0]) == (
            [f"kept ap:ovr awake ({reason})"],
            reason,
            start,
        )
    else:
        assert lines[2] == "kept ap:ovr awake (no handoff note after 30s)"
        assert event["reason"] == "no handoff note"
        [request] = handoffs.list_handoffs("agent-practice", inbox=True)
        assert handoffs_deliver.acknowledge_receipt(request, now=clock[0]) is not None
        herdr.calls.clear()
        assert (
            desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, opts) == lines
        )
        assert any(c[:3] == ["agent", "prompt", "ovr-ap"] for c in herdr.calls)
        received, retried = handoffs.list_handoffs("agent-practice", include_done=True)
        assert (received.id, received.delivered, retried.delivered) == (
            request.id,
            start + 30,
            None,
        )
    assert herdr.closed() == []


def test_dry_run_reports_without_touching_the_desk(divs: Divs) -> None:
    _idle_for(30 * MIN)
    herdr, ap = FakeHerdr(), [divs["agent-practice"]]
    lines = desk_sleep.sleep_desks(ap, herdr, divs, _opts(dry_run=True))
    assert lines == ["would sleep ap:ovr after a handoff note"]
    assert handoffs.list_handoffs("agent-practice", inbox=True) == []
    assert herdr.closed() == []


def test_sleep_prints_each_line_as_it_happens(divs: Divs) -> None:
    _idle_for(30 * MIN)
    herdr, said = FakeHerdr(), list[str]()
    clock = [time.time()]

    def pause(seconds: float) -> None:
        assert said == [
            "asked ap:ovr for a handoff note",
            "waiting up to 30s for handoff notes from ap:ovr",
        ]
        clock[0] += seconds

    opts = replace(
        _opts(wait_s=30.0, clock=lambda: clock[0], pause=pause), say=said.append
    )
    lines = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, opts)
    assert said == lines
    assert len(lines) == 3


def test_regular_activity_record_keeps_the_idle_clock_honest(divs: Divs) -> None:
    now = time.time()
    oversee_sessions.record_session_start("ap:ovr", "wH2:p7", now=now - 3 * 3600)
    snap = desk_idle.Herdr.read(FakeHerdr())
    desk_wake.record_activity(divs, snap, now - 30 * MIN)
    view = _observe(FakeHerdr(), divs)
    assert view.idle_s >= 30 * MIN - 5


def test_oversee_never_resolves_as_a_desk(divs: Divs) -> None:
    for name in ("oversee", "oversee:ovr", "oversee-runs"):
        assert divisions.find_desk(name, divs) is None
    assert desk_wake.wake_division("oversee", "test", runner=FakeHerdr()) == "skipped"
    for name in ("ovr-ap", "ap:ovr", "ovr:ap"):
        assert divisions.find_desk(name, divs) == divs["agent-practice"]


@dataclass
class FakeEnsure:
    calls: list[oversee.OverseeOptions] = field(default_factory=list)

    def __call__(
        self, opts: oversee.OverseeOptions, **_kw: object
    ) -> oversee.OverseeResult:
        self.calls.append(opts)
        return oversee.OverseeResult("restarted", "wH2", "wH2:p11", moved_to_top=False)


def test_wake_starts_only_a_sleeping_desk(divs: Divs) -> None:
    ensure = FakeEnsure()
    start = (ensure, None)
    assert (
        desk_wake.wake_division("ap", "t", runner=FakeHerdr(), start=start) == "awake"
    )
    assert ensure.calls == []
    gone = FakeHerdr(leader=None, workspace=False)
    assert desk_wake.wake_division("ap", "t", runner=gone, start=start) == "stopped"
    desk_wake.record_sleep("ovr-ap", {"slept_at": time.time() - 600, "rss_kib": 2048})
    asleep = FakeHerdr(leader=None)
    assert desk_wake.wake_division("ap", "t", runner=asleep, start=start).startswith(
        "failed:"
    )
    assert ensure.calls == []
    assert not asleep.closed()
    assert desk_wake.state_file("ovr-ap").exists()


def test_wake_marker_cleanup_retry(divs: Divs, monkeypatch: pytest.MonkeyPatch) -> None:
    asleep = FakeHerdr(leader=None)
    desk_wake.record_sleep(
        "ovr-ap",
        {
            "agent": "ovr-ap",
            "workspace": "wH2",
            "pane": "wH2:p9",
            "transition": "marker",
            "phase": "sleeping",
            "slept_at": time.time() - 600,
            "rss_kib": 2048,
        },
    )
    desk_wake.log_event("desk-sleep")
    attempts: list[str] = []

    def create(*args):
        attempts.append("launch")
        args[-1](asleep.pane)
        asleep.leader = "idle"

    monkeypatch.setattr(oversee, "start_owned_desk", create)
    monkeypatch.setattr(
        desk_wake, "validate", lambda *args, **kwargs: len(asleep.closed()) < 2
    )
    assert desk_wake.wake_division("ap", "t", runner=asleep).startswith("failed:")
    assert desk_wake.slept_record("ovr-ap")["phase"] == "cleanup"
    assert desk_wake.wake_division("ap", "t", runner=asleep) == "started"
    assert desk_wake.wake_division("ap", "t", runner=asleep) == "awake"
    assert attempts == ["launch"]
    assert asleep.closed() == ["wH2:p9", "wH2:p9"]
    [event] = _events("desk-wake")
    slept_s = event["slept_s"]
    assert (event["rss_kib"], isinstance(event["latency_s"], float)) == (2048, True)
    assert isinstance(slept_s, float)
    assert slept_s >= 600
    assert not desk_wake.state_file("ovr-ap").exists()


def test_waking_an_awake_desk_only_lists_herdr_state(divs: Divs) -> None:
    herdr = FakeHerdr()
    assert desk_wake.wake_division("ap", "t", runner=herdr) == "awake"
    assert {c[1] for c in herdr.calls} == {"list"}


def test_deliver_preserves_queued_notice_for_legacy_desk(divs: Divs) -> None:
    unread_at_wake: list[int] = []
    ensure = FakeEnsure()

    def waker(target: str, reason: str) -> str:
        unread_at_wake.append(len(handoffs.list_handoffs("agent-practice", inbox=True)))
        return desk_wake.wake_division(
            target, reason, runner=FakeHerdr(leader=None), start=(ensure, None)
        )

    item = handoffs.add_handoff(handoffs.HandoffInput("agent-practice", "T", "M"))
    desk_hook.register(waker)
    sent, failed = handoffs_deliver.deliver_pending(division="agent-practice")
    assert ([h.id for h in sent], failed, unread_at_wake, len(ensure.calls)) == (
        [item.id],
        [],
        [0],
        0,
    )
    assert len(handoffs.list_handoffs("agent-practice", inbox=True)) == 1


def test_owner_answer_stays_queued_for_unverified_legacy_desk(
    divs: Divs,
) -> None:
    ensure = FakeEnsure()
    desk_hook.register(
        lambda t, r: desk_wake.wake_division(
            t, r, runner=FakeHerdr(leader=None), start=(ensure, None)
        )
    )
    row = JsonObject(id="q1", division="agent-practice", kind="question", answer="Yes")
    decision_routes.route_dialog(row, {}, time.time())
    [item] = handoffs.list_handoffs("agent-practice")
    assert (item.title, len(ensure.calls)) == ("Owner answer (q1)", 0)


def test_producers_wake_the_division_desk(
    divs: Divs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_DIVISION", "books")
    woken: list[tuple[str, str]] = []

    def record(target: str, reason: str, **_kw: object) -> str:
        if divisions.find_desk(target, divs) is not None:
            woken.append((target, reason.split()[0]))
        return "awake"

    monkeypatch.setattr(desk_wake, "wake_division", record)
    add = ["brief", "add", "--division", "ap", "--title", "T", "--summary", "S"]
    words = ["--subject", "please look at this", "--kind", "wake", "hello"]
    cmds = (
        ["handoff", "add", "ap", "Do it", "Details"],
        [*add, "--severity", "info"],
        [*add, "--severity", "info", "--work", "action"],
        [*add, "--severity", "blocker"],
        [*add, "--severity", "info", "--run", "d-1"],
        ["message", "ovr-ap", *words],
    )
    assert [cli.main(c) for c in cmds] == [0] * len(cmds)
    assert woken == [
        ("agent-practice", "handoff"),
        ("agent-practice", "brief"),
        ("agent-practice", "brief"),
        ("agent-practice", "brief"),
        ("ovr-ap", "message"),
        ("agent-practice", "handoff"),
    ]


def test_invalid_receipt_bytes_require_reconciliation(divs: Divs) -> None:
    desk_wake.record_sleep("ovr-ap", {})
    path = desk_wake.state_file("ovr-ap")
    _ = path.write_bytes(b"\xff")
    runner = FakeHerdr(leader=None)
    assert "reconcile" in desk_wake.desk_lines(runner, divs)[0]
    assert desk_wake.wake_division("ap", "t", runner=runner).startswith("failed:")
    assert not runner.closed()
    assert path.read_bytes() == b"\xff"


def test_missing_replacement_cannot_confirm_empty_tab(divs: Divs) -> None:
    desk_wake.record_sleep(
        "ovr-ap",
        JsonObject(
            version=2,
            agent="ovr-ap",
            division="agent-practice",
            workspace="wH2",
            server="test-server",
            phase="event",
            transition="token",
            pane="wH2:p9",
            tab="t9",
            marker="10:125",
            replacement="wH2:p7",
            replacement_tab="",
        ),
    )
    runner = FakeHerdr(calls=[["pane", "close", "wH2:p7"]])
    desk_wake.log_event("desk-sleep")
    assert "failed:" in desk_wake.wake_division("ap", "t", runner=runner)
    assert desk_wake.slept_record("ovr-ap")["phase"] == "event"
    assert not _events("desk-wake")


def test_desks_status_lists_awake_and_sleeping(divs: Divs) -> None:
    assert desk_wake.desk_lines(FakeHerdr(), divs)[0].endswith("awake (idle, claude)")
    desk_wake.record_sleep("ovr-ap", {"slept_at": time.time(), "rss_kib": 3 * 1024})
    lines = desk_wake.desk_lines(FakeHerdr(leader=None), divs)
    assert "reconcile" in lines[0]
    assert "1 reconcile" in lines[-1]


def test_relabel_keeps_the_sleeping_marker_until_a_leader_returns() -> None:
    tab = JsonObject(tab_id="t1", label="ap:ovr-sleeping")
    pane = JsonObject(pane_id="wH2:p9", tab_id="t1")
    idx = relabel_match.WorkspaceIndex({"t1": [pane]}, {}, {})
    led = relabel_match.WorkspaceIndex({"t1": [pane]}, {"wH2:p9": "ovr-ap"}, {})
    assert relabel_match.primary_tab_label("ap:ovr", tab, idx) == "ap:ovr-sleeping"
    assert relabel_match.primary_tab_label("ap:ovr", tab, led) == "ap:ovr"


def test_dispatch_queue_and_clean_wait_info_briefs_stay_quiet(
    divs: Divs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del divs
    woken: list[tuple[str, str]] = []
    monkeypatch.setattr(
        desk_wake, "wake_division", lambda t, r, **_k: woken.append((t, r)) or "awake"
    )
    flushed: list[str] = []
    mp = monkeypatch.setattr
    mp(
        desk_notices.message_delivery,
        "flush_pointers",
        lambda q="", **_k: flushed.append(q) or [],
    )
    oversee_flushed: list[bool] = []
    mp(
        desk_notices.desk_handoffs,
        "flush_oversee",
        lambda *_a, **_k: oversee_flushed.append(True) or [],
    )
    assert cli.main(["brief", "list", "--division", "ap"]) == 0

    def perm(role: str, _r: int, ov: str | None) -> herdr_launch.PermSpec:
        return herdr_launch.PermSpec(ov or "default", role)

    entry = dispatch_queue_store.QueuedDispatch(
        "q-wait", 0.0, "/srv/repo", "Fix", "build", "agent-practice", reason="RAM short"
    )
    _ = dispatch_queue_store.enqueue(entry)

    def fake_launch(
        o: dispatch_worker.DispatchOptions,
        e: dispatch_queue_store.QueuedDispatch,
        **kw: str,
    ) -> dispatch_worker.DispatchResult:
        return dispatch_worker.DispatchResult(
            "", Path(o.repo), e.division, "", "", o.mode, o.kind, **kw
        )

    t0 = dispatch_queue.LONG_WAIT_S
    _ = dispatch_queue.drain(
        perm, now=t0 + 60.0, launch=lambda o, e: fake_launch(o, e, queued=e.id)
    )
    [notice] = briefs.list_briefs("agent-practice")
    assert (notice.severity, notice.title) == ("info", "Dispatch q-wait queued 31 min")
    assert woken == []
    assert "agent-practice" not in flushed
    _ = dispatch_queue.drain(
        perm, now=t0 + 120.0, launch=lambda o, e: fake_launch(o, e, error="boom")
    )
    assert any("q-wait failed" in r for t, r in woken if t == "agent-practice")

    _ = dispatch_queue_store.queue_file().write_text("{corrupt", encoding="utf-8")
    assert (dispatch_queue_store.entries(), bool(oversee_flushed)) == ((), True)
    assert wake.pointer_mark("oversee").with_suffix(".oversee-owed").exists()
    assert any("corrupt" in b.title for b in briefs.list_briefs("oversee"))

    alt = tmp_path / "alt-state"
    clean_wait.report_expired(
        alt, {"p9": "closed"}, {"p9": ("24h", "agent-practice")}, dry_run=False
    )
    ap_in = handoffs.list_handoffs("agent-practice", inbox=True)
    assert not any("pane p9" in h.message for h in ap_in)
    [notice] = briefs.list_briefs("agent-practice", state_dir=alt)
    assert (notice.severity, notice.title) == (
        "info",
        "clean: closed waiting worker pane p9",
    )
    assert divisions.read_json_list(alt / "handoffs/inbox/agent-practice.json") == []
    assert not wake.pointer_mark("agent-practice", alt).exists()


def test_decisions_tick_uses_3s_herdr_timeout_and_notifies_briefs_when_scan_fails(
    divs: Divs, monkeypatch: pytest.MonkeyPatch
) -> None:
    del divs
    seen: list[tuple[str, float]] = []

    def fail_runner(program: str, *, seconds: float) -> object:
        seen.append((program, seconds))
        return lambda _argv: CommandResult(TIMED_OUT)

    monkeypatch.setattr(decision_queue, "make_runner", fail_runner)
    monkeypatch.setattr(decisions_cli, "make_runner", fail_runner)
    brief = briefs.add_brief(
        briefs.BriefInput("agent-practice", "Brief", "Needs review\nescalate: oversee"),
        now=5,
    )
    assert cli.main(["decisions", "scan"], now=10) == 0
    assert not decision_queue.tick(20.0)
    assert seen == [("herdr", 3.0), ("herdr", 3.0)]
    [row] = decision_records.list_decisions()
    assert row["notified"] == f"decision:{brief.id}:review"
    assert handoffs.list_handoffs("oversee", inbox=True)
    assert wake.pointer_mark("oversee").with_suffix(".oversee-owed").exists()


def test_oversee_and_start_wrappers_flush_pointers_selectively(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from argparse import Namespace

    from agent_ops import desk_handoffs, message_delivery

    flushed: list[str] = []
    monkeypatch.setattr(
        desk_handoffs, "flush_oversee_wake", lambda _m: flushed.append("oversee")
    )
    monkeypatch.setattr(
        message_delivery, "flush_pointers", lambda **_k: flushed.append("ptr") or []
    )
    monkeypatch.setattr(
        desk_cli.division_ready_stall,
        "check_plan_units",
        lambda *_: flushed.append("plan scan"),
    )
    cases = ((True, "p1", 0), (False, "", 0), (True, "", 1), (True, "", 0))
    for rotate, pane, code in cases:
        monkeypatch.setattr(oversee, "cmd_oversee_args", lambda *_, rc=code: rc)
        args = Namespace(rotate=rotate, handoff_pane=pane, spawn_route=False)
        assert desk_cli.oversee_cmd(args, pytest.fail, 1.0) == code
    assert flushed == ["plan scan", "oversee"]
    for route in (False, True):
        args = Namespace(spawn_route=route)
        assert desk_sleep.start_cmd(lambda *_: 0, args, 1.0, ".") == 0
    assert flushed == ["plan scan", "oversee", "ptr"]


def test_unreceivable_leader_inbox_returns_to_oversee(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded = divisions.parse_divisions({"agent-practice": {"short": "practice"}})
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    inp = handoffs.HandoffInput
    stale = handoffs.add_handoff(
        inp("agent:ovr-ap", "Message for ovr-ap", "read the remit", inbox=True),
        now=1.0,
        receipt="h-message-21877234b0fd2e90c191",
    )
    bare, acked = (
        handoffs.add_handoff(inp("ap", "Message for ovr-ap", m, inbox=True), now=t)
        for m, t in (("bare ap mail", 2.0), ("already read", 3.0))
    )
    assert handoffs.acknowledge(acked, now=4.0) is not None
    _ = wake.pointer_mark("ap").write_text("ovr-ap", encoding="utf-8")
    held = [
        handoffs.add_handoff(inp(q, "T", "k", inbox=True), now=1.0).id
        for q in ("agent:ao-build", "agent:ovr-practice", "agent-practice")
    ]
    w = JsonObject(name="ovr-practice", agent_status="working", workspace_id="wH2")
    live = FakeHerdr(leader=None, workers=[w])
    for server in (FakeHerdr(), FakeHerdr(leader=None)):
        assert desk_ready.wake_idle_ready("", 8000.0, herdr=server) == []
    assert [handoffs.find_handoff(i).done for i in (stale.id, bare.id)] == [None, None]
    assert wake.pointer_mark("ap").is_file()
    assert desk_ready.wake_idle_ready("", 9000.0, herdr=live) == []
    got = [handoffs.find_handoff(i) for i in (stale.id, bare.id)]
    assert [(h.done, h.delivered) for h in got if h] == [(9000.0, 9000.0)] * 2
    copies = handoffs.list_handoffs(divisions.OVERSEE_DIVISION, inbox=True)
    assert [item.message for item in copies] == [
        f"Unreceivable agent:ovr-ap {stale.id}. read the remit",
        f"Unreceivable ap {bare.id}. bare ap mail",
    ]
    assert [handoffs.find_handoff(i).done for i in (*held, acked.id)] == [None] * 4
    assert not wake.pointer_mark("ap").exists()
    assert wake.pointer_mark("oversee").with_suffix(".oversee-owed").is_file()


def install_owned_waker(
    monkeypatch: pytest.MonkeyPatch, runner: FakeHerdr
) -> list[str]:
    launches: list[str] = []
    runner.leader = None

    def launch(owner, ws, herdr, _perms, reserve):
        div, _configured = owner
        assert ws == "wH2"
        assert herdr is runner
        runner.pane = "wH2:p11"
        reserve(runner.pane)
        launches.append(div.tag)
        runner.leader = "idle"

    monkeypatch.setattr(oversee, "start_owned_desk", launch)
    desk_hook.register(lambda t, r: desk_wake.wake_division(t, r, runner=runner))
    return launches


def test_deliver_starts_sleeping_desk_before_queuing_the_notice(
    divs: Divs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _idle_for(30 * MIN)
    _write_handoff()
    runner = FakeHerdr()
    [slept] = desk_sleep.sleep_desks([divs["agent-practice"]], runner, divs, _opts())
    assert slept.startswith("slept")
    item = handoffs.add_handoff(
        handoffs.HandoffInput("agent-practice", "Title", "Message")
    )
    launches = install_owned_waker(monkeypatch, runner)
    sent, failed = handoffs_deliver.deliver_pending(division="agent-practice")
    assert [h.id for h in sent] == [item.id]
    assert not failed
    assert launches == ["ap"]
    assert runner.closed() == ["wH2:p7", "wH2:p9"]
    assert len(handoffs.list_handoffs("agent-practice", inbox=True)) == 1
    assert desk_wake.wake_division("ap", "retry", runner=runner) == "awake"
    assert len(_events("desk-wake")) == 1


def test_owner_answer_wakes_a_verified_sleeping_desk(
    divs: Divs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _idle_for(30 * MIN)
    _write_handoff()
    runner = FakeHerdr()
    [slept] = desk_sleep.sleep_desks([divs["agent-practice"]], runner, divs, _opts())
    assert slept.startswith("slept")
    launches = install_owned_waker(monkeypatch, runner)

    row = JsonObject(id="q1", division="agent-practice", kind="question", answer="Yes")
    decision_routes.route_dialog(row, {}, time.time())

    assert launches == ["ap"]


def test_sleep_owner_chats_closes_idle_division_chat_and_exempts_oversee(
    divs: Divs, tmp_path: Path
) -> None:
    from agent_ops import chat, config

    assert config.load_config().owner_chat_idle_minutes == 60
    cfg_file = tmp_path / "custom-config.toml"
    _ = cfg_file.write_text("[desks]\nowner_chat_idle_minutes = 90\n", encoding="utf-8")
    assert config.load_config(cfg_file).owner_chat_idle_minutes == 90

    chat.save_subject(
        chat.Subject(
            "agent-practice-owner-chat",
            "agent-practice owner chat",
            division="agent-practice",
            pane_id="wA1:c1",
            agent="ao-ap-chat",
        )
    )
    chat.save_subject(
        chat.Subject(
            "oversee-owner-chat",
            "oversee owner chat",
            division="oversee",
            pane_id="wO1:c1",
            agent="ao-ov-chat",
        )
    )

    closed: list[str] = []
    now = [10_000.0]

    def runner(args: Sequence[str]) -> CommandResult:
        if list(args[:2]) == ["workspace", "list"]:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "result": {
                            "workspaces": [
                                {"workspace_id": "wA1", "label": "ap:ovr"},
                                {"workspace_id": "wO1", "label": "oversee"},
                            ]
                        }
                    }
                ),
            )
        if list(args[:2]) == ["agent", "list"]:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "result": {
                            "agents": [
                                {
                                    "pane_id": "wA1:c1",
                                    "name": "ao-ap-chat",
                                    "agent_status": "idle",
                                    "completion_seq": 1,
                                    "kind": "agy",
                                },
                                {
                                    "pane_id": "wO1:c1",
                                    "name": "ao-ov-chat",
                                    "agent_status": "idle",
                                    "completion_seq": 1,
                                    "kind": "agy",
                                },
                            ]
                        }
                    }
                ),
            )
        if list(args[:2]) == ["agent", "read"]:
            return CommandResult(0, "> \n")
        if list(args[:2]) == ["pane", "close"]:
            closed.append(args[2])
            return CommandResult(0, "{}")
        return CommandResult(0, "{}")

    opts = _opts(clock=lambda: now[0])
    # First observation records start of idle period; not idle for 3600s yet.
    assert desk_sleep.sleep_owner_chats([divs["agent-practice"]], runner, opts) == []
    now[0] += 59 * MIN
    assert desk_sleep.sleep_owner_chats([divs["agent-practice"]], runner, opts) == []
    assert closed == []

    # At 60m, dry-run reports without closing.
    now[0] += 1 * MIN
    dry = desk_sleep.sleep_owner_chats(
        [divs["agent-practice"]], runner, _opts(dry_run=True, clock=lambda: now[0])
    )
    assert dry == ["would close owner chat agent-practice-owner-chat (agent-practice)"]
    assert closed == []

    # Real run closes non-oversee owner chat and leaves oversee-owner-chat untouched.
    real = desk_sleep.sleep_owner_chats([divs["agent-practice"]], runner, opts)
    assert real == ["closed owner chat agent-practice-owner-chat (agent-practice)"]
    assert closed == ["wA1:c1"]


def test_standing_desk_briefs_forbid_in_session_cron() -> None:
    from agent_ops import oversee_target

    div = divisions.Division("agent-practice")
    for brief in (
        oversee_target.general_target().brief,
        oversee_target.division_brief(div, {"agent-practice": div}),
    ):
        assert "Never use in-session cron, loop, or schedule tools" in brief
        assert "agent-ops handoff add --after" in brief


def test_standing_desk_briefs_request_unsandboxed_agent_ops_on_agy() -> None:
    from agent_ops import oversee_target

    div = divisions.Division("agent-practice")
    for brief in (
        oversee_target.general_target().brief,
        oversee_target.division_brief(div, {"agent-practice": div}),
    ):
        assert "BypassSandbox=true" in brief
        for cmd in (
            "dispatch",
            "dispatch-batch",
            "integrate",
            "clean",
            "handoff ack --dispatched",
        ):
            assert cmd in brief


def test_wake_division_inbox_falls_back_to_ensure_oversee(
    divs: Divs, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import division_pause

    ensure = FakeEnsure()
    start = (ensure, None)
    gone = FakeHerdr(leader=None, workspace=False)
    assert desk_wake.wake_division("ap", "inbox", runner=gone, start=start) == "started"
    assert len(ensure.calls) == 1
    assert ensure.calls[0].division == "agent-practice"

    # Paused division does not auto-launch via ensure_oversee.
    monkeypatch.setattr(division_pause, "paused", lambda: {"agent-practice"})
    assert desk_wake.wake_division("ap", "inbox", runner=gone, start=start) == "stopped"
    assert len(ensure.calls) == 1


def test_flush_oversee_wake_and_notify_wake_missing_herdr_agent(
    divs: Divs, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from argparse import Namespace

    from agent_ops import desk_handoffs, desk_ready, message_delivery, message_pointer

    woken: list[tuple[str, str]] = []
    desk_hook.register(lambda t, r: woken.append((t, r)) or "started")
    missing = message_pointer.PointerResult(
        queue="agent-practice",
        agent="ovr-ap",
        typed=False,
        notified=(),
        detail="no Herdr agent matched ovr-ap",
    )
    monkeypatch.setattr(message_delivery, "flush_pointers", lambda *_a, **_k: [missing])
    monkeypatch.setattr(desk_handoffs, "flush_oversee", lambda *_a, **_k: [])
    monkeypatch.setattr(desk_ready, "wake_idle_ready", lambda *_a, **_k: [])

    desk_handoffs.flush_oversee_wake(1000.0)
    assert woken == [("agent-practice", "inbox")]

    woken.clear()
    args = Namespace(division="agent-practice", handoff_command="deliver", timed=False)
    _, code = desk_handoffs.notify(args, 1000.0)
    assert code == 0
    assert woken == [("agent-practice", "inbox")]
    assert "[wake: started]" in capsys.readouterr().out


def test_vanished_capacity_rearms_once_and_resolves_its_disposition(divs: Divs) -> None:
    division = "agent-practice"
    root = divisions.state_path()
    disposition = briefs.add_brief(
        briefs.BriefInput(
            division,
            "Waiting for capacity",
            "defer capacity q-gone handoff h-work",
            "decision",
        ),
        now=100,
    )
    first = ready_work_evidence.deferrals(division, root, moment=2000)
    later = ready_work_evidence.deferrals(division, root, moment=4000)
    assert first.reconsider == later.reconsider == {"handoff h-work": 2000}
    [record] = briefs.list_briefs(division, include_resolved=True)
    assert record.id == disposition.id
    assert record.resolved == 2000


def test_wake_retries_a_start_whose_replacement_pane_closed(
    divs: Divs, monkeypatch: pytest.MonkeyPatch
) -> None:
    asleep = FakeHerdr(leader=None)
    desk_wake.record_sleep(
        "ovr-ap",
        JsonObject(
            agent="ovr-ap",
            workspace="wH2",
            pane="wH2:p9",
            transition="marker",
            phase="starting",
            replacement="wH2:gone",
            replacement_tab="gone",
            slept_at=100,
        ),
    )
    desk_wake.log_event("desk-sleep")

    def create(*args):
        args[-1](asleep.pane)
        asleep.leader = "idle"

    monkeypatch.setattr(oversee, "start_owned_desk", create)
    monkeypatch.setattr(desk_wake, "validate", lambda *a, **k: not asleep.closed())
    assert desk_wake.wake_division("ap", "t", runner=asleep) == "started"
    assert asleep.closed() == ["wH2:p9"]
    assert not desk_wake.state_file("ovr-ap").exists()


def test_ready_work_can_wake_an_interactive_background_desk(divs: Divs) -> None:
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "Cross-division action",
            "Review the handoff",
            "info",
            work="action",
        ),
        now=100,
    )
    row = JsonObject(
        name="ovr-ap",
        pane_id="wH2:p7",
        workspace_id="wH2",
        agent_status="working",
        background_working=True,
        interactive_ready=False,
    )
    runner = FakeHerdr(leader=None, workers=[row])
    assert desk_ready.wake_idle_ready("ap", 500, herdr=runner) == []
    row["interactive_ready"] = True
    assert desk_ready.wake_idle_ready("ap", 501, herdr=runner) == ["agent-practice"]


def test_wake_finishes_start_after_the_marker_has_already_closed(divs: Divs) -> None:
    desk_wake.record_sleep(
        "ovr-ap",
        JsonObject(
            version=2,
            agent="ovr-ap",
            division="agent-practice",
            workspace="wH2",
            server="test-server",
            phase="starting",
            transition="marker",
            pane="wH2:p9",
            tab="t9",
            marker="10:125",
            replacement="wH2:p7",
            replacement_tab="t7",
            slept_at=100,
        ),
    )
    desk_wake.log_event("desk-sleep")
    runner = FakeHerdr()
    assert desk_wake.wake_division("ap", "t", runner=runner) == "started"
    assert not runner.closed()
    assert not desk_wake.state_file("ovr-ap").exists()
    assert len(_events("desk-wake")) == 1
