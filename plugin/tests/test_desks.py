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
    briefs,
    clean_wait,
    cli,
    config,
    decision_queue,
    decision_records,
    decision_routes,
    decisions_cli,
    desk_close,
    desk_hook,
    desk_idle,
    desk_sleep,
    desk_wake,
    dispatch_queue,
    dispatch_queue_store,
    dispatch_worker,
    division_pause,
    divisions,
    handoffs,
    handoffs_deliver,
    herdr_launch,
    oversee,
    oversee_sessions,
    prompts,
    relabel_match,
    runs,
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
            row = {"name": "ovr-ap", "agent": "claude", "agent_status": self.leader}
            row.update({"state_change_seq": 5, "workspace_id": "wH2"})
            row.update({"pane_id": "wH2:p7", "interactive_ready": True})
            agents.append(JsonObject(row))
        ws = [{"workspace_id": "wA1", "label": "ap:ao"}]
        if self.workspace:
            ws.append({"workspace_id": "wH2", "label": "ap:ovr"})
        pane = {"workspace_id": "wH2", "pane_id": "wH2:p7", "tab_id": "t7"}
        tabs = [{"tab_id": f"t{i}", "label": x} for i, x in enumerate(self.tabs)]
        fg = [{"pid": 4242}, {"pid": 4243}]
        table: dict[tuple[str, ...], object] = {
            ("workspace", "list"): {"workspaces": ws},
            ("agent", "list"): {"agents": agents},
            ("pane", "list"): {"panes": [pane]},
            ("tab", "list"): {"tabs": tabs},
            ("tab", "create"): {"root_pane": {"pane_id": "wH2:p9"}},
            ("pane", "process-info"): {
                "process_info": {"shell_pid": 10, "foreground_processes": fg}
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
def divs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Divs:
    loaded = divisions.parse_divisions(
        {"agent-practice": {"short": "ap", "repos": [str(tmp_path)]}}
    )
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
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
        (replace(CLEAN, int_tabs=("ap:ovr-int-a",)), "1 int: tab(s)"),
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
    assert _observe(FakeHerdr(tabs=["ap:ovr", "ap:ovr-int-chat"]), divs).int_tabs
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
    assert (create[create.index("--label") + 1], herdr.closed()) == (
        "ap:ovr-sleeping",
        ["wH2:p7"],
    )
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
    assert line.startswith("slept ap:ovr")
    assert line.endswith("; started again: work arrived while it slept")
    # add_handoff asks first, while the agent still runs; the recheck asks again.
    assert woken == ["agent-practice", "agent-practice"]


def test_busy_desk_is_not_slept(divs: Divs) -> None:
    _idle_for(30 * MIN)
    _write_handoff()
    herdr = FakeHerdr(tabs=["ap:ovr", "ap:ovr-int-chat"])
    lines = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, _opts())
    assert (lines, herdr.closed()) == (["kept ap:ovr awake (1 int: tab(s))"], [])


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
    assert lines[1].startswith("slept ap:ovr")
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
        assert (received.id, received.delivered, retried.delivered) == (
            request.id,
            start + 30,
            None,
        )
    assert herdr.closed() == []


def test_paused_run_allows_desk_sleep_and_resume_wakes_it(
    divs: Divs, tmp_path: Path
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
    lines = desk_sleep.sleep_desks(targets, herdr, divs, _opts())
    assert lines == ["kept ap:ovr awake (1 active worker(s))"]
    _ = division_pause.change(["ap"], pause=True, now=now)
    slept = desk_sleep.sleep_desks(targets, herdr, divs, _opts(proc=tmp_path))
    assert (slept, herdr.closed()) == (["slept ap:ovr (0 MiB freed)"], ["wH2:p7"])
    ensure = FakeEnsure()
    desk_hook.register(
        lambda t, r: desk_wake.wake_division(
            t, r, runner=FakeHerdr(leader=None), start=(ensure, None)
        )
    )
    resumed = division_pause.change(["ap"], pause=False, now=now)
    assert (resumed, [c.division for c in ensure.calls]) == (
        ["agent-practice: resumed."],
        ["ap"],
    )
    assert _events("desk-wake")[0]["reason"] == "division resumed"


def test_dry_run_reports_without_touching_the_desk(divs: Divs) -> None:
    _idle_for(30 * MIN)
    herdr, ap = FakeHerdr(), [divs["agent-practice"]]
    lines = desk_sleep.sleep_desks(ap, herdr, divs, _opts(dry_run=True))
    assert (
        lines,
        handoffs.list_handoffs("agent-practice", inbox=True),
        herdr.closed(),
    ) == (
        ["would sleep ap:ovr after a handoff note"],
        [],
        [],
    )


def test_oversee_never_resolves_as_a_desk(divs: Divs) -> None:
    for name in ("oversee", "oversee:ovr", "oversee-runs"):
        assert desk_wake.resolve(name, divs) is None
    assert desk_wake.wake_division("oversee", "test", runner=FakeHerdr()) == "skipped"
    for name in ("ovr-ap", "ap:ovr", "ovr:ap"):
        assert desk_wake.resolve(name, divs) == divs["agent-practice"]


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
    assert desk_wake.wake_division("ap", "t", runner=asleep, start=start) == "started"
    assert [c.division for c in ensure.calls] == ["ap"]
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


def test_deliver_starts_sleeping_desk_before_queuing_the_notice(divs: Divs) -> None:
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
        1,
    )
    assert len(handoffs.list_handoffs("agent-practice", inbox=True)) == 1


def test_owner_answer_routed_from_decisions_starts_the_sleeping_desk(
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
    assert (item.title, len(ensure.calls)) == ("Owner answer (q1)", 1)


def test_producers_wake_the_division_desk(
    divs: Divs, monkeypatch: pytest.MonkeyPatch
) -> None:
    woken: list[tuple[str, str]] = []

    def record(target: str, reason: str, **_kw: object) -> str:
        if desk_wake.resolve(target, divs) is not None:
            woken.append((target, reason.split()[0]))
        return "awake"

    monkeypatch.setattr(desk_wake, "wake_division", record)
    add = ["brief", "add", "--division", "ap", "--title", "T", "--summary", "S"]
    words = ["--subject", "please look at this", "--kind", "wake", "hello"]
    cmds = (
        ["handoff", "add", "ap", "Do it", "Details"],
        [*add, "--severity", "info"],
        [*add, "--severity", "blocker"],
        [*add, "--severity", "info", "--run", "d-1"],
        ["message", "ovr-ap", *words],
    )
    assert [cli.main(c) for c in cmds] == [0, 0, 0, 0, 0]
    assert woken == [
        ("agent-practice", "handoff"),
        ("agent-practice", "brief"),
        ("agent-practice", "brief"),
        ("ovr-ap", "message"),
        ("agent-practice", "handoff"),
    ]


def test_desks_status_lists_awake_and_sleeping(divs: Divs) -> None:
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
    led = relabel_match.WorkspaceIndex({"t1": [pane]}, {"wH2:p9": "ovr-ap"}, {})
    assert relabel_match.primary_tab_label("ap:ovr", tab, idx) == "ap:ovr-sleeping"
    assert relabel_match.primary_tab_label("ap:ovr", tab, led) == "ap:ovr"


def test_sleep_threshold_comes_from_config(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    assert config.load_config(path).desk_sleep_minutes == 20
    _ = path.write_text("[desks]\nsleep_after_minutes = 45\n")
    assert config.load_config(path).desk_sleep_minutes == 45


def test_rotation_policy_never_sleeps_division_desks() -> None:
    from agent_ops import rotate_policy

    idle = rotate_policy.IDLE_ROTATE_SECONDS + 60
    div = rotate_policy.RotationState(
        "idle", idle, False, is_division=True, idle_s=idle
    )
    ovr = rotate_policy.RotationState(
        "idle", idle, False, is_division=False, idle_s=idle
    )
    assert rotate_policy.rotation_action(div) == "skip"
    assert rotate_policy.rotation_action(ovr) == "rotate"


def test_gap14_dispatch_queue_and_clean_wait_briefs_wake_desks(
    divs: Divs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del divs
    woken: list[tuple[str, str]] = []
    monkeypatch.setattr(
        desk_wake, "wake_division", lambda t, r, **_k: woken.append((t, r)) or "awake"
    )
    flushed: list[str] = []
    monkeypatch.setattr(
        desk_close.message_delivery,
        "flush_pointers",
        lambda q="": flushed.append(q) or [],
    )
    oversee_flushed: list[bool] = []
    monkeypatch.setattr(
        desk_close.desk_handoffs,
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

    def still_queued(
        opts: dispatch_worker.DispatchOptions, e: dispatch_queue_store.QueuedDispatch
    ) -> dispatch_worker.DispatchResult:
        return dispatch_worker.DispatchResult(
            "", Path(opts.repo), e.division, "", "", opts.mode, opts.kind, queued=e.id
        )

    _ = dispatch_queue.drain(
        perm, now=dispatch_queue.LONG_WAIT_S + 60.0, launch=still_queued
    )
    assert any("queued 31 min" in r for t, r in woken if t == "agent-practice")
    assert "agent-practice" in flushed

    def fail_launch(
        opts: dispatch_worker.DispatchOptions, e: dispatch_queue_store.QueuedDispatch
    ) -> dispatch_worker.DispatchResult:
        return dispatch_worker.DispatchResult(
            "", Path(opts.repo), e.division, "", "", opts.mode, opts.kind, error="boom"
        )

    _ = dispatch_queue.drain(
        perm, now=dispatch_queue.LONG_WAIT_S + 120.0, launch=fail_launch
    )
    assert any("q-wait failed" in r for t, r in woken if t == "agent-practice")

    qfile = dispatch_queue_store.queue_file()
    _ = qfile.write_text("{corrupt", encoding="utf-8")
    assert dispatch_queue_store.entries() == ()
    assert oversee_flushed
    assert wake.pointer_mark("oversee").with_suffix(".oversee-owed").exists()
    assert any("corrupt" in b.title for b in briefs.list_briefs("oversee"))

    alt_state = tmp_path / "alt-state"
    clean_wait.report_expired(
        alt_state, {"p9": "closed"}, {"p9": ("24h", "agent-practice")}, dry_run=False
    )
    assert not any(
        "pane p9" in h.message
        for h in handoffs.list_handoffs("agent-practice", inbox=True)
    )
    inbox = divisions.read_json_list(alt_state / "handoffs/inbox/agent-practice.json")
    assert len(inbox) == 1
    assert "closed waiting worker pane p9" in str(inbox[0].get("message", ""))
    assert wake.pointer_mark("agent-practice", alt_state).exists()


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
        briefs.BriefInput("agent-practice", "Brief", "Needs review"), now=5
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
    from types import SimpleNamespace

    from agent_ops import desk_handoffs, message_delivery

    flushed: list[str] = []
    monkeypatch.setattr(
        desk_handoffs, "flush_oversee_wake", lambda _m: flushed.append("oversee")
    )
    monkeypatch.setattr(
        message_delivery, "flush_pointers", lambda *_a: flushed.append("ptr") or []
    )
    assert (
        desk_sleep.oversee_cmd(
            lambda _a, _p: 0, SimpleNamespace(rotate=True, handoff_pane=""), None, 1.0
        )
        == 0
    )
    assert (
        desk_sleep.oversee_cmd(
            lambda _a, _p: 0,
            SimpleNamespace(rotate=True, handoff_pane="w1:p1"),
            None,
            1.0,
        )
        == 0
    )
    assert (
        desk_sleep.oversee_cmd(
            lambda _a, _p: 1, SimpleNamespace(rotate=True, handoff_pane=""), None, 1.0
        )
        == 1
    )
    assert (
        desk_sleep.start_cmd(
            lambda _a, _m, _c: 0, SimpleNamespace(spawn_route=True), 1.0, "."
        )
        == 0
    )
    assert (
        desk_sleep.start_cmd(
            lambda _a, _m, _c: 0, SimpleNamespace(spawn_route=False), 1.0, "."
        )
        == 0
    )
    assert flushed == ["oversee", "ptr"]
