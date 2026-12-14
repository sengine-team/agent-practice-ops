"""Idle division desks sleep to free RAM and wake when work arrives for them."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    cli,
    config,
    decision_routes,
    desk_hook,
    desk_idle,
    desk_sleep,
    desk_wake,
    division_pause,
    divisions,
    handoffs,
    handoffs_deliver,
    oversee,
    oversee_sessions,
    prompts,
    relabel_match,
    runs,
)
from agent_ops.commands import CommandResult
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

MIN = 60.0
CLEAN = desk_idle.DeskView(status="idle", idle_s=30 * MIN)
PROMPT = "\u276f"
EMPTY_SCREEN = f"some output\n{PROMPT} \n"


@dataclass
class FakeHerdr:
    """A Herdr server with one ``ap:ovr`` desk; it records every call."""

    leader: str | None = "idle"
    screen: str = EMPTY_SCREEN
    tabs: list[str] = field(default_factory=lambda: ["ap:ovr"])
    workers: list[JsonObject] = field(default_factory=list[JsonObject])
    calls: list[list[str]] = field(default_factory=list[list[str]])
    workspace: bool = True
    on_create: Callable[[], object] | None = None
    prompt_error: str = ""

    def _data(self, args: Sequence[str]) -> object:
        agents: list[JsonObject] = list(self.workers)
        if self.leader is not None:
            agents.append(
                JsonObject(
                    name="ovr-ap",
                    agent="claude",
                    agent_status=self.leader,
                    state_change_seq=5,
                    workspace_id="wH2",
                    pane_id="wH2:p7",
                    interactive_ready=True,
                )
            )
        workspaces = [{"workspace_id": "wA1", "label": "ap:ao"}]
        if self.workspace:
            workspaces.append({"workspace_id": "wH2", "label": "ap:ovr"})
        table: dict[tuple[str, ...], object] = {
            ("workspace", "list"): {"workspaces": workspaces},
            ("agent", "list"): {"agents": agents},
            ("pane", "list"): {
                "panes": [{"workspace_id": "wH2", "pane_id": "wH2:p7", "tab_id": "t7"}]
            },
            ("tab", "list"): {
                "tabs": [
                    {"tab_id": f"t{i}", "label": x} for i, x in enumerate(self.tabs)
                ]
            },
            ("tab", "create"): {"root_pane": {"pane_id": "wH2:p9"}},
            ("pane", "process-info"): {
                "process_info": {
                    "shell_pid": 10,
                    "foreground_processes": [{"pid": 4242}, {"pid": 4243}],
                }
            },
        }
        return table.get(tuple(args[:2]), {})

    def __call__(self, args: Sequence[str]) -> CommandResult:
        self.calls.append(list(args))
        if list(args[:2]) == ["tab", "create"] and self.on_create is not None:
            _ = self.on_create()
        if list(args[:2]) == ["agent", "read"]:
            return CommandResult(0, self.screen)
        if list(args[:2]) == ["agent", "prompt"] and self.prompt_error:
            return CommandResult(1, "", self.prompt_error)
        return CommandResult(0, json.dumps({"result": self._data(args)}))

    def closed(self) -> list[str]:
        return [c[2] for c in self.calls if c[:2] == ["pane", "close"]]


@pytest.fixture
def divs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> dict[str, divisions.Division]:
    loaded = divisions.parse_divisions(
        {"agent-practice": {"short": "ap", "repos": [str(tmp_path)]}}
    )
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    return loaded


def _events(kind: str) -> list[JsonObject]:
    path = Path(os.environ["XDG_STATE_HOME"]) / "agent-ops" / "events.jsonl"
    if not path.is_file():
        return []
    rows = [JsonObject(json.loads(line)) for line in path.read_text().splitlines()]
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
    proc: Path | None = None,
) -> desk_sleep.SleepOptions:
    return desk_sleep.SleepOptions(
        idle_after_s=20 * MIN,
        wait_s=wait_s,
        poll_s=1.0,
        dry_run=dry_run,
        clock=clock,
        pause=pause,
        proc=Path("/proc") if proc is None else proc,
    )


# The idle predicate: each blocking condition keeps the desk awake on its own.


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
        (replace(CLEAN, int_tabs=("ap:ovr-int-a",)), "1 int: tab(s)"),
        (replace(CLEAN, handoffs=("h-1", "h-2")), "2 undelivered handoff(s)"),
        (replace(CLEAN, inbox=("h-message-1",)), "1 unread inbox message(s)"),
    ],
)
def test_each_condition_blocks_sleep(view: desk_idle.DeskView, reason: str) -> None:
    assert desk_idle.idle_blockers(view, 20 * MIN) == [reason]


def _observe(
    herdr: FakeHerdr, divs: dict[str, divisions.Division]
) -> desk_idle.DeskView:
    snap = desk_idle.Herdr.read(herdr)
    div = divs["agent-practice"]
    leader = snap.leader(div, divs)
    assert leader is not None
    return desk_idle.observe(div, leader, snap, divs)


def test_observe_reads_every_condition_from_herdr_and_state(
    divs: dict[str, divisions.Division],
) -> None:
    _idle_for(30 * MIN)
    assert desk_idle.idle_blockers(_observe(FakeHerdr(), divs), 20 * MIN) == []

    assert _observe(FakeHerdr(screen=f"{PROMPT} half typed"), divs).draft
    dialog = FakeHerdr(screen="Pick one\nEnter to select · Esc to cancel")
    assert _observe(dialog, divs).question == "question dialog open"
    assert _observe(FakeHerdr(tabs=["ap:ovr", "ap:ovr-int-chat"]), divs).int_tabs
    worker = JsonObject(name="ao-w", agent_status="working", workspace_id="wA1")
    assert _observe(FakeHerdr(workers=[worker]), divs).workers == ("ao-w",)

    item = handoffs.add_handoff(handoffs.HandoffInput("agent-practice", "T", "M"))
    assert _observe(FakeHerdr(), divs).handoffs == (item.id,)
    _ = handoffs.update_handoff(item.id, lambda h: replace(h, delivered=time.time()))
    note = handoffs.HandoffInput("agent-practice", "N", "hello", inbox=True)
    unread = handoffs.add_handoff(note)
    assert _observe(FakeHerdr(), divs).inbox == (unread.id,)


def test_open_owner_question_blocks_only_when_this_desk_is_asking(
    divs: dict[str, divisions.Division],
) -> None:
    _idle_for(30 * MIN)
    path = divisions.state_path() / "decisions.json"
    waiting = {"id": "b-old", "kind": "question", "division": "agent-practice"}
    divisions.atomic_write(path, json.dumps([waiting]))
    assert _observe(FakeHerdr(), divs).question == ""
    divisions.atomic_write(path, json.dumps([{**waiting, "active": True}]))
    assert _observe(FakeHerdr(), divs).question == "open owner question b-old"


# Sleeping a desk.


def test_idle_desk_with_handoff_sleeps_and_keeps_its_workspace(
    divs: dict[str, divisions.Division], tmp_path: Path
) -> None:
    _idle_for(30 * MIN)
    _write_handoff()
    proc = tmp_path / "proc"
    for pid, pages in ((4242, 1000), (4243, 500), (99, 7)):
        (proc / str(pid)).mkdir(parents=True)
        _ = (proc / str(pid) / "statm").write_text(f"9 {pages} 0")
    herdr = FakeHerdr()
    lines = desk_sleep.sleep_desks(
        [divs["agent-practice"]], herdr, divs, _opts(proc=proc)
    )
    kib = 1500 * os.sysconf("SC_PAGE_SIZE") // 1024
    assert lines == [f"slept ap:ovr ({kib // 1024} MiB freed)"]
    create = next(c for c in herdr.calls if c[:2] == ["tab", "create"])
    assert create[create.index("--label") + 1] == "ap:ovr-sleeping"
    assert herdr.closed() == ["wH2:p7"]
    assert not any(c[:2] == ["workspace", "close"] for c in herdr.calls)
    [event] = _events("desk-sleep")
    assert (event["division"], event["rss_kib"]) == ("agent-practice", kib)
    assert desk_wake.slept_record("ovr-ap")["rss_kib"] == kib


def test_work_that_arrives_while_closing_starts_the_desk_again(
    divs: dict[str, divisions.Division],
) -> None:
    _idle_for(30 * MIN)
    _write_handoff()
    woken: list[str] = []
    desk_hook.register(lambda target, reason: woken.append(target) or "started")
    late = handoffs.HandoffInput("agent-practice", "Late", "arrived mid-close")
    herdr = FakeHerdr(on_create=lambda: handoffs.add_handoff(late))
    [line] = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, _opts())
    assert line.startswith("slept ap:ovr")
    assert line.endswith("; started again: work arrived while it slept")
    # add_handoff asks first, while the agent still runs; the recheck asks again.
    assert woken == ["agent-practice", "agent-practice"]


def test_busy_desk_is_not_slept(divs: dict[str, divisions.Division]) -> None:
    _idle_for(30 * MIN)
    _write_handoff()
    herdr = FakeHerdr(tabs=["ap:ovr", "ap:ovr-int-chat"])
    lines = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, _opts())
    assert lines == ["kept ap:ovr awake (1 int: tab(s))"]
    assert herdr.closed() == []


def test_desk_without_note_is_asked_then_sleeps_when_it_writes_one(
    divs: dict[str, divisions.Division], monkeypatch: pytest.MonkeyPatch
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
    assert lines[1].startswith("slept ap:ovr")
    every = handoffs.list_handoffs("agent-practice", include_done=True)
    [request] = [h for h in every if h.inbox]
    assert request.message.startswith(desk_idle.SLEEP_REQUEST_MARK)
    assert request.done is not None


@pytest.mark.parametrize("error", ["", "target refused the prompt"])
def test_desk_without_a_note_stays_awake(
    divs: dict[str, divisions.Division], error: str
) -> None:
    _idle_for(30 * MIN)
    herdr = FakeHerdr(prompt_error=error)
    start = time.time()
    clock = [start]

    def pause(seconds: float) -> None:
        clock[0] += seconds

    opts = _opts(wait_s=30.0, clock=lambda: clock[0], pause=pause)
    lines = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, opts)
    [event] = _events("desk-sleep-skipped")
    if error:
        reason = f"handoff request held: herdr agent prompt failed (1): {error}"
        assert lines == [f"kept ap:ovr awake ({reason})"]
        assert event["reason"] == reason
        assert clock[0] == start
    else:
        assert lines[1] == "kept ap:ovr awake (no handoff note after 30s)"
        assert event["reason"] == "no handoff note"
        [request] = handoffs.list_handoffs("agent-practice", inbox=True)
        assert handoffs_deliver.acknowledge_receipt(request, now=clock[0]) is not None
        herdr.calls.clear()
        assert (
            desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, opts) == lines
        )
        assert any(c[:3] == ["agent", "prompt", "ovr-ap"] for c in herdr.calls)
        received, retried = handoffs.list_handoffs("agent-practice", include_done=True)
        assert (received.id, received.delivered) == (request.id, start + 30)
        assert retried.delivered is None
    assert herdr.closed() == []


def test_paused_run_allows_desk_sleep_and_resume_wakes_it(
    divs: dict[str, divisions.Division], tmp_path: Path
) -> None:
    _idle_for(30 * MIN)
    _write_handoff()
    now = time.time()
    runs.create_run(
        runs.Run("r-desk", "Open work", now, now + 3600, 0.0, 1, repos=(str(tmp_path),))
    )
    targets = [divs["agent-practice"]]
    worker = JsonObject(name="ao-w", agent_status="working", workspace_id="wA1")
    herdr = FakeHerdr(workers=[worker])
    assert desk_sleep.sleep_desks(targets, herdr, divs, _opts()) == [
        "kept ap:ovr awake (1 active worker(s); 1 active run(s))"
    ]
    _ = division_pause.change(["ap"], pause=True, now=now)
    assert desk_sleep.sleep_desks(targets, herdr, divs, _opts(proc=tmp_path)) == [
        "slept ap:ovr (0 MiB freed)"
    ]
    assert herdr.closed() == ["wH2:p7"]
    ensure = FakeEnsure()
    desk_hook.register(
        lambda target, reason: desk_wake.wake_division(
            target, reason, runner=FakeHerdr(leader=None), start=(ensure, None)
        )
    )
    assert division_pause.change(["ap"], pause=False, now=now) == [
        "agent-practice: resumed."
    ]
    assert [call.division for call in ensure.calls] == ["ap"]
    [event] = _events("desk-wake")
    assert event["reason"] == "division resumed"


def test_dry_run_reports_without_touching_the_desk(
    divs: dict[str, divisions.Division],
) -> None:
    _idle_for(30 * MIN)
    herdr = FakeHerdr()
    lines = desk_sleep.sleep_desks(
        [divs["agent-practice"]], herdr, divs, _opts(dry_run=True)
    )
    assert lines == ["would sleep ap:ovr after a handoff note"]
    assert handoffs.list_handoffs("agent-practice", inbox=True) == []
    assert herdr.closed() == []


def test_oversee_never_resolves_as_a_desk(divs: dict[str, divisions.Division]) -> None:
    for name in ("oversee", "oversee:ovr", "oversee-runs"):
        assert desk_wake.resolve(name, divs) is None
    assert desk_wake.wake_division("oversee", "test", runner=FakeHerdr()) == "skipped"
    assert desk_wake.resolve("ovr-ap", divs) == divs["agent-practice"]
    assert desk_wake.resolve("ap:ovr", divs) == divs["agent-practice"]


# Waking a desk.


@dataclass
class FakeEnsure:
    calls: list[oversee.OverseeOptions] = field(
        default_factory=list[oversee.OverseeOptions]
    )

    def __call__(
        self, opts: oversee.OverseeOptions, **_kw: object
    ) -> oversee.OverseeResult:
        self.calls.append(opts)
        return oversee.OverseeResult("restarted", "wH2", "wH2:p11", moved_to_top=False)


def test_wake_starts_only_a_sleeping_desk(divs: dict[str, divisions.Division]) -> None:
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
    assert desk_wake.wake_division("ap", "t", runner=asleep, start=start) == "started"
    assert [c.division for c in ensure.calls] == ["ap"]
    [event] = _events("desk-wake")
    assert event["rss_kib"] == 2048
    assert isinstance(event["latency_s"], float)
    slept_s = event["slept_s"]
    assert isinstance(slept_s, float)
    assert slept_s >= 600
    assert not desk_wake.state_file("ovr-ap").exists()


def test_waking_an_awake_desk_only_lists_herdr_state(
    divs: dict[str, divisions.Division],
) -> None:
    herdr = FakeHerdr()
    assert desk_wake.wake_division("ap", "t", runner=herdr) == "awake"
    assert {c[1] for c in herdr.calls} == {"list"}


def test_deliver_starts_sleeping_desk_before_queuing_the_notice(
    divs: dict[str, divisions.Division],
) -> None:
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
    assert ([h.id for h in sent], failed) == ([item.id], [])
    assert unread_at_wake == [0]
    assert len(ensure.calls) == 1
    assert len(handoffs.list_handoffs("agent-practice", inbox=True)) == 1


def test_owner_answer_routed_from_decisions_starts_the_sleeping_desk(
    divs: dict[str, divisions.Division],
) -> None:
    ensure = FakeEnsure()
    desk_hook.register(
        lambda target, reason: desk_wake.wake_division(
            target, reason, runner=FakeHerdr(leader=None), start=(ensure, None)
        )
    )
    row = JsonObject(id="q1", division="agent-practice", kind="question", answer="Yes")
    decision_routes.route_dialog(row, {}, time.time())
    [item] = handoffs.list_handoffs("agent-practice")
    assert item.title == "Owner answer (q1)"
    assert len(ensure.calls) == 1


def test_producers_wake_the_division_desk(
    divs: dict[str, divisions.Division], monkeypatch: pytest.MonkeyPatch
) -> None:
    woken: list[tuple[str, str]] = []

    def record(target: str, reason: str, **_kw: object) -> str:
        if desk_wake.resolve(target, divs) is not None:
            woken.append((target, reason.split()[0]))
        return "awake"

    monkeypatch.setattr(desk_wake, "wake_division", record)
    assert cli.main(["handoff", "add", "ap", "Do it", "Details"]) == 0
    add = ["brief", "add", "--division", "ap", "--title", "T", "--summary", "S"]
    assert cli.main([*add, "--severity", "info"]) == 0
    assert cli.main([*add, "--severity", "blocker"]) == 0
    assert cli.main([*add, "--severity", "info", "--run", "d-1"]) == 0
    words = ["--subject", "please look at this", "--kind", "wake", "hello"]
    assert cli.main(["message", "ovr-ap", *words]) == 0
    assert woken == [
        ("agent-practice", "handoff"),
        ("agent-practice", "brief"),
        ("agent-practice", "brief"),
        ("ovr-ap", "message"),
    ]


def test_desks_status_lists_awake_and_sleeping(
    divs: dict[str, divisions.Division],
) -> None:
    assert desk_wake.desk_lines(FakeHerdr(), divs)[0].endswith("awake (idle, claude)")
    desk_wake.record_sleep("ovr-ap", {"slept_at": time.time(), "rss_kib": 3 * 1024})
    lines = desk_wake.desk_lines(FakeHerdr(leader=None), divs)
    assert "sleeping since" in lines[0]
    assert "3 MiB freed" in lines[0]
    assert lines[-1] == "desks: 0 awake, 1 sleeping, 0 stopped; oversee never sleeps"


def test_relabel_keeps_the_sleeping_marker_until_a_leader_returns() -> None:
    tab = JsonObject(tab_id="t1", label="ap:ovr-sleeping")
    pane = JsonObject(pane_id="wH2:p9", tab_id="t1")
    idx = relabel_match.WorkspaceIndex({"t1": [pane]}, {}, {})
    assert relabel_match.primary_tab_label("ap:ovr", tab, idx) == "ap:ovr-sleeping"
    led = relabel_match.WorkspaceIndex({"t1": [pane]}, {"wH2:p9": "ovr-ap"}, {})
    assert relabel_match.primary_tab_label("ap:ovr", tab, led) == "ap:ovr"


def test_sleep_threshold_comes_from_config(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    assert config.load_config(path).desk_sleep_minutes == 20
    _ = path.write_text("[desks]\nsleep_after_minutes = 45\n")
    assert config.load_config(path).desk_sleep_minutes == 45
