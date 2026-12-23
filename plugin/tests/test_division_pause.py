"""Paused divisions: the tick and its timer jobs leave their work untouched."""

from __future__ import annotations

import ast
import json
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import test_desks as desks
from agent_ops import (
    cli,
    cli_parallel,
    desk_hook,
    desk_idle,
    desk_sleep,
    dispatch,
    dispatch_queue,
    dispatch_worktree,
    dispatch_worktree_integration,
    dispatch_worktree_store,
    division_pause,
    divisions,
    handoffs,
    handoffs_deliver,
    handoffs_orders,
    herdr_launch,
    leader_load,
    offload_return,
    offload_return_collect,
    runs,
    wake,
)
from agent_ops import dispatch_queue_store as store
from agent_ops.commands import CommandResult
from agent_ops.jsontypes import JsonObject
from agent_ops.runs import Run
from test_desks import divs as divs

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult

ACTIVE = ("agent-practice", "sys", "omarchy", "image-services")
ACTIVE += ("data-engine", "oversee")
PAUSED = ("books", "public-domain", "scans", "ebooks", "herdr", "media")
PAUSED += ("homelab", "finance", "education", "storefront", "demo-game", "demo-child")


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Configure every seeded division, each owning one repo under ``tmp_path``."""
    folder = tmp_path / "config" / "agent-ops"
    folder.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    body = "".join(
        f'[divisions.{name}]\nrepos = ["{tmp_path / "repos" / name}"]\n'
        for name in (*ACTIVE[:-1], *PAUSED)
    )
    _ = (folder / "config.toml").write_text(body, encoding="utf-8")
    return tmp_path / "repos"


def _pause(*names: str) -> None:
    _ = division_pause.change(names, pause=True, now=100.0)


def test_seed_pauses_and_resumes_through_the_cli(
    config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    del config
    assert cli.main(["divisions", "resume", *ACTIVE]) == 0
    assert cli.main(["divisions", "pause", *PAUSED]) == 0
    text = capsys.readouterr().out
    assert "oversee: never paused; General Staff always runs." in text
    assert "warning" not in text
    assert all(f"{name}: paused." in text for name in PAUSED)
    assert division_pause.paused() == frozenset(PAUSED)
    assert cli.main(["divisions", "pause", "books", "oversee"]) == 0
    text = capsys.readouterr().out
    assert "books: already paused." in text
    assert cli.main(["divisions", "paused", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"paused": sorted(PAUSED)}
    assert cli.main(["divisions", "resume", "books"]) == 0
    assert "books: resumed." in capsys.readouterr().out
    assert "books" not in division_pause.paused()
    assert cli.main(["divisions", "--json"]) == 0


def test_unknown_names_warn_and_a_bad_store_pauses_nothing(
    config: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    del config
    assert cli.main(["divisions", "pause", "bookz"]) == 0
    assert "bookz is not a configured division" in capsys.readouterr().out
    assert cli.main(["divisions", "resume", "bookz", "media"]) == 0
    assert "media: was not paused." in capsys.readouterr().out
    assert cli.main(["divisions", "paused"]) == 0
    assert capsys.readouterr().out == "No divisions are paused.\n"
    store_file = division_pause.divisions.state_path() / division_pause.STORE
    _ = store_file.write_text("{not json", encoding="utf-8")
    assert division_pause.paused() == frozenset()


def test_runs_resolve_to_their_division(config: Path) -> None:
    _pause("books")
    run = Run("r-b", "Goal", 1.0, 500.0, 0.0, 1, units_repo=str(config / "books"))
    assert division_pause.run_division(run) == "books"
    assert division_pause.run_paused(run)
    other = replace(run, units_repo=None, repos=(str(config / "sys"),))
    assert not division_pause.run_paused(other)
    assert division_pause.unpaused([run, other]) == [other]
    assert division_pause.run_division(replace(run, units_repo=None)) == ""


def _queue_handoffs() -> tuple[handoffs.Handoff, handoffs.Handoff]:
    def add(division: str) -> handoffs.Handoff:
        return handoffs.add_handoff(
            handoffs.HandoffInput(division, f"Task {division}", "Synthetic"), now=1000.0
        )

    return add("books"), add("sys")


def test_handoff_deliver_leaves_paused_division_handoffs_queued(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del config
    woke: list[str] = []
    real = wake.wake_agent

    def fake_wake(agent: str, body: str, **kw: object) -> wake.WakeResult:
        woke.append(agent)
        return real(agent, body, **kw)

    monkeypatch.setattr(wake, "wake_agent", fake_wake)
    held, live = _queue_handoffs()
    _pause("books")
    sent, failed = handoffs_deliver.deliver_pending(now=1010.0)
    assert ([h.id for h in sent], failed) == ([live.id], [])
    assert handoffs.find_handoff(held.id) == held
    _ = division_pause.change(["books"], pause=False, now=1020.0)
    sent, _failed = handoffs_deliver.deliver_pending(now=1030.0)
    assert [h.id for h in sent] == [held.id]
    assert len(woke) == 2


def test_standing_order_reminders_skip_paused_divisions(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del config
    held, live = _queue_handoffs()
    _pause("books")
    sent: list[str] = []

    def remind(
        item: handoffs.Handoff, *_a: object
    ) -> tuple[handoffs.Handoff | None, str | None]:
        sent.append(item.id)
        return item, None

    monkeypatch.setattr(handoffs_orders, "needs_reminder", lambda *_a: True)
    monkeypatch.setattr(handoffs_deliver, "_send_reminder", remind)
    reminded, _failed = handoffs_deliver.remind_standing(now=5000.0)
    assert [h.id for h in reminded] == sent == [live.id]
    assert handoffs.find_handoff(held.id) == held


def _perm(role: str, _rev: int, override: str | None) -> herdr_launch.PermSpec:
    return herdr_launch.PermSpec(override or "default", role)


def test_queue_drain_leaves_paused_division_entries_queued(config: Path) -> None:
    del config
    for entry_id, division in (("q-1", "books"), ("q-2", "sys")):
        base = store.QueuedDispatch(entry_id, 1.0, "/srv/repo", "Fix", "build", "x")
        _ = store.enqueue(replace(base, division=division))
    _pause("books")
    launched: list[str] = []

    def launch(opts: DispatchOptions, entry: store.QueuedDispatch) -> DispatchResult:
        del opts
        launched.append(entry.id)
        raise RuntimeError("stop after recording")

    with pytest.raises(RuntimeError):
        _ = dispatch_queue.drain(_perm, now=60.0 * 60 * 2, launch=launch)
    assert launched == ["q-2"]
    (book,) = (e for e in store.entries() if e.id == "q-1")
    assert book.launching_pid == 0


def test_dispatch_integration_skips_paused_divisions(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del config
    rows = [
        dispatch_worktree.DispatchWorktree(
            f"d-{name}", name, "/r", "/w", "b", "c", "claude", 1.0
        )
        for name in ("books", "sys")
    ]
    merged: list[str] = []

    def integrate(
        records: list[dispatch_worktree.DispatchWorktree], *_args: object
    ) -> list[dispatch_worktree.IntegrateResult]:
        merged.extend(rec.dispatch_id for rec in records)
        return [rec.result("merged") for rec in records]

    monkeypatch.setattr(dispatch_worktree, "load_worktrees", lambda _s: rows)
    monkeypatch.setattr(dispatch_worktree_integration, "integrate_group", integrate)
    monkeypatch.setattr(dispatch_worktree_store, "live_agent_statuses", lambda _h: {})
    _pause("books")
    _ = dispatch_worktree.integrate_completed()
    assert merged == ["d-sys"]


def test_offload_return_skips_paused_divisions(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del config
    for name in ("books", "sys"):
        offload_return.remember(
            offload_return.RemoteDispatch(
                f"d-{name}", name, "/r", "build", "laptop", "laptop", "/x"
            )
        )
    seen: list[str] = []

    def collect_one(
        rec: offload_return.RemoteDispatch, *_a: object
    ) -> tuple[offload_return.RemoteDispatch, str]:
        seen.append(rec.dispatch_id)
        return rec, ""

    monkeypatch.setattr(offload_return_collect, "_collect_one", collect_one)
    _pause("books")
    assert offload_return_collect.collect(now=10.0) == []
    assert seen == ["d-sys"]


def test_tick_schedule_starts_no_service_for_a_paused_run(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    books = Run("r-books", "w", 1.0, 900.0, 0.0, 1, units_repo=str(config / "books"))
    sys_run = replace(books, id="r-sys", units_repo=str(config / "sys"))
    monkeypatch.setattr(dispatch, "all_runs", lambda: [books, sys_run])
    calls: list[list[str]] = []

    def runner(_program: str, *, seconds: float) -> Runner:
        del seconds

        def systemctl(args: Sequence[str]) -> CommandResult:
            calls.append(list(args))
            return CommandResult(0)

        return systemctl

    monkeypatch.setattr(dispatch, "make_runner", runner)
    _pause("books")
    assert cli.main(["tick-schedule"], now=100.0) == 0
    assert calls[0][3:] == [
        "agent-ops-tick-run@r-sys.service",
        "agent-ops-tick-dispatches.service",
    ]


def test_isolated_tick_skips_paused_runs_and_resumes_them(
    config: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in ("books", "sys"):
        runs.create_run(
            Run(f"r-{name}", "w", 1.0, 9e9, 0.0, 1, units_repo=str(config / name))
        )
    monkeypatch.setattr(
        dispatch, "tick_summary", lambda run, *_a: f"processed {run.id}"
    )
    monkeypatch.setattr(cli_parallel, "cmd_tick_dispatches", lambda: 0)
    assert cli.main(["divisions", "pause", "books"]) == 0
    _ = capsys.readouterr()
    assert cli.main(["tick"], now=100.0) == 0
    assert capsys.readouterr().out.splitlines() == ["processed r-sys"]
    assert cli.main(["tick", "r-books"], now=100.0) == 0
    assert capsys.readouterr().out == (
        "Run r-books skipped because division books is paused.\n"
    )
    loaded = runs.load_run("r-books")
    assert loaded is not None
    assert loaded.status == "running"
    assert cli.main(["divisions", "resume", "books"]) == 0
    _ = capsys.readouterr()
    assert cli.main(["tick"], now=100.0) == 0
    assert sorted(capsys.readouterr().out.splitlines()) == [
        "processed r-books",
        "processed r-sys",
    ]


def test_paused_desk_sleeps_past_queued_work_but_waits_for_workers(
    divs: desks.Divs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desks._idle_for(30 * desks.MIN)
    desks._write_handoff()
    now = time.time()
    runs.create_run(
        runs.Run("r-desk", "Open work", now, now + 3600, 0.0, 1, repos=(str(tmp_path),))
    )
    targets = [divs["agent-practice"]]
    worker = JsonObject(name="ao-w", agent_status="working", workspace_id="wA1")
    herdr = desks.FakeHerdr(workers=[worker])
    lines = desk_sleep.sleep_desks(targets, herdr, divs, desks._opts())
    assert lines == ["kept ap:ovr awake (1 active worker(s))"]
    _ = division_pause.change(["ap"], pause=True, now=now)
    held = desk_sleep.sleep_desks(targets, herdr, divs, desks._opts())
    assert held == ["kept ap:ovr awake (1 active worker(s))"]
    _ = handoffs.add_handoff(handoffs.HandoffInput("agent-practice", "T", "M"))
    _ = handoffs.add_handoff(
        handoffs.HandoffInput("agent-practice", "N", "hello", inbox=True)
    )
    woken: list[str] = []
    desk_hook.register(lambda t, r: woken.append(t) or "started")
    herdr = desks.FakeHerdr()
    slept = desk_sleep.sleep_desks(targets, herdr, divs, desks._opts(proc=tmp_path))
    assert (slept, herdr.closed()) == (["slept ap:ovr (0 MiB freed)"], ["wH2:p7"])
    assert woken == []
    launches = desks.install_owned_waker(monkeypatch, herdr)
    resumed = division_pause.change(["ap"], pause=False, now=now)
    assert (resumed, launches) == (
        ["agent-practice: resumed."],
        ["ap"],
    )
    assert desks._events("desk-wake")[0]["reason"] == "division resumed"


def _pause_notices(herdr: desks.FakeHerdr) -> list[tuple[str, str, str]]:
    sent: list[tuple[str, str, str]] = []

    def send(div: str, key: str, body: str) -> bool:
        sent.append((div, key, body))
        return True

    snap = desk_idle.Herdr.read(herdr)
    desk_hook.register_pause(lambda t, b: leader_load.pause_notice(t, b, snap, send))
    lines = division_pause.change(["ap"], pause=True, now=time.time())
    assert len(lines) == 1
    return sent


def test_pause_skips_notice_for_an_idle_empty_division(divs: desks.Divs) -> None:
    del divs
    assert _pause_notices(desks.FakeHerdr(leader="idle")) == []


def test_pause_notifies_a_busy_lead(divs: desks.Divs) -> None:
    del divs
    sent = _pause_notices(desks.FakeHerdr(leader="working"))
    assert [(d, b) for d, _k, b in sent] == [
        ("agent-practice", division_pause.PAUSE_NOTICE)
    ]
    assert sent[0][1].startswith("division-paused:")
    assert "do not restart services" in division_pause.PAUSE_NOTICE


def test_pause_notifies_an_idle_lead_with_a_live_dispatch(divs: desks.Divs) -> None:
    del divs
    worker = JsonObject(name="ao-w", agent_status="working", workspace_id="wA1")
    sent = _pause_notices(desks.FakeHerdr(leader="idle", workers=[worker]))
    assert [s[0] for s in sent] == ["agent-practice"]


def test_repeat_pause_sends_no_second_notice(divs: desks.Divs) -> None:
    del divs
    assert len(_pause_notices(desks.FakeHerdr(leader="working"))) == 1
    assert _pause_notices(desks.FakeHerdr(leader="working")) == []


def test_every_pointer_flush_says_what_a_paused_desk_holds() -> None:
    """A new caller must choose: see "Pointer flushes" in division-pause.md."""
    unsaid: list[str] = []
    for source in Path(divisions.__file__).parent.rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            called = ast.unparse(node.func).rpartition(".")[2]
            said = any(
                word.arg == "hold_paused" and ast.unparse(word.value) != "()"
                for word in node.keywords
            )
            if called == "flush_pointers" and not said:
                unsaid.append(f"{source.name}:{node.lineno}")
    assert unsaid == []
