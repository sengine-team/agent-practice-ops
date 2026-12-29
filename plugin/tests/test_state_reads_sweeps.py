"""One unreadable state file holds only the work that needs it."""

from __future__ import annotations

import os
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean_wait,
    desk_handoffs,
    desk_ready,
    dirty_inspect,
    dirty_report,
    dispatch_launch,
    dispatch_queue_launch,
    dispatch_queue_store,
    dispatch_worker,
    dispatch_worktree_integration,
    dispatch_worktree_store,
    dispatch_worktree_target,
    divisions,
    garden_plans,
    handoffs_deliver,
    message_ceiling,
    message_stale,
    verification_full,
    verification_push,
)
from agent_ops.commands import CommandResult
from test_state_reads import BAD

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def _root() -> Path:
    return divisions.state_path()


def _bad(name: str) -> Path:
    path = _root() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(BAD, encoding="utf-8")
    return path


def _bad_queue(division: str) -> Path:
    return _bad(f"briefs/{division}.json")


def _bad_holds() -> None:
    path = verification_push._holds_path(None)  # pyright: ignore[reportPrivateUsage]  # test reads the store name
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(BAD, encoding="utf-8")


def _fail(*_: object, **__: object) -> None:
    raise divisions.StateReadError(_root() / "x.json", "bad")


def _titles(division: str = "oversee") -> list[str]:
    return [b.title for b in briefs.list_briefs(division)]


def _reported() -> bool:
    return any(t.startswith("Unreadable state file") for t in _titles())


def _unexpected(*_: object, **__: object) -> None:
    raise AssertionError("must not run")


def _recording(sent: list[str]) -> Callable[..., None]:
    def run(command: list[str], **_: object) -> None:
        sent.append(command[-1])

    return run


def test_expired_wait_is_reported_to_the_other_divisions() -> None:
    path = _bad_queue("alpha")
    notes = {"p1": ("limit", "alpha"), "p2": ("limit", "beta")}
    clean_wait.report_expired(_root(), {"p1": "", "p2": ""}, notes, dry_run=False)
    assert _titles("beta") == ["clean: closed waiting worker pane p2"]
    assert path.read_text(encoding="utf-8") == BAD
    assert _reported()


def test_stale_message_check_goes_past_a_bad_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [SimpleNamespace(id="a"), SimpleNamespace(id="b")]
    seen: list[str] = []

    def load(key: str, **_: object) -> None:
        if key == "a":
            _fail()
        seen.append(key)

    monkeypatch.setattr(message_stale, "open_receipts", lambda *_a, **_k: rows)
    monkeypatch.setattr(message_stale, "_scan_errors", lambda _: ())
    monkeypatch.setattr(message_stale, "finding", lambda r: r.id)
    monkeypatch.setattr(message_stale.receipts, "load_receipt", load)
    monkeypatch.setattr(message_stale.receipts, "stale", lambda *_: False)
    result = message_stale.check_stale(escalate=False, now=1.0)
    assert seen == ["b"]
    assert result.errors == ("a",)
    assert _reported()


def test_standing_order_reminders_go_past_a_bad_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    items = [SimpleNamespace(division=d, inbox=False, runs=()) for d in ("a", "b")]

    def send(item: SimpleNamespace, *_: object) -> tuple[object, None]:
        if item.division == "a":
            _fail()
        return item, None

    monkeypatch.setattr(handoffs_deliver.handoffs, "list_handoffs", lambda _: items)
    monkeypatch.setattr(handoffs_deliver._orders, "needs_reminder", lambda *_: True)  # pyright: ignore[reportPrivateUsage]  # choose the sweep's items
    monkeypatch.setattr(handoffs_deliver, "_send_reminder", send)
    reminded, failed = handoffs_deliver.remind_standing(now=1.0)
    assert reminded == [items[1]]
    assert failed == ["a"]
    assert _reported()


def _no_herdr(_: object) -> CommandResult:
    return CommandResult(1, "", "no herdr")


def test_ready_wake_goes_past_a_bad_file(monkeypatch: pytest.MonkeyPatch) -> None:
    found = {n: divisions.Division(n) for n in ("alpha", "beta")}
    seen: list[str] = []

    def retire(div: divisions.Division, *_: object) -> list[object]:
        seen.append(div.name)
        _fail()
        return []

    monkeypatch.setattr(desk_ready.divisions, "load_divisions", lambda: found)
    monkeypatch.setattr(desk_ready, "_retire_superseded_ready_notices", retire)
    with pytest.raises(divisions.StateReadError):
        _ = desk_ready.wake_idle_ready("", 1.0, herdr=_no_herdr)
    assert seen == ["alpha", "beta"]


def test_ceiling_alerts_go_past_a_bad_file(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def alert(queue: str, _: object) -> bool:
        seen.append(queue)
        _fail()
        return True

    notices = {"a": ["1"], "b": ["2"]}
    monkeypatch.setattr(message_ceiling.wake, "muted_notices", lambda: notices)
    monkeypatch.setattr(message_ceiling, "_alert", alert)
    message_ceiling.raise_ceiling_alerts()
    assert seen == ["a", "b"]


def test_oversee_flush_keeps_the_caller_running(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(desk_handoffs.handoffs, "mark_oversee_owed", _fail)
    monkeypatch.setattr(desk_handoffs, "flush_oversee", _fail)
    desk_handoffs._flush_oversee_message(1.0)  # pyright: ignore[reportPrivateUsage]  # the guarded step
    assert "Cannot read state file" in capsys.readouterr().err


def test_one_bad_repository_does_not_stop_plan_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repos = [tmp_path / "a", tmp_path / "b"]
    seen: list[Path] = []

    def reverify(repo: Path, _: object) -> list[object]:
        seen.append(repo)
        if repo == repos[0]:
            _fail()
        return []

    monkeypatch.setattr(garden_plans, "reverify", reverify)
    assert garden_plans.reverify_plans(repos, {}, now=1.0) == []
    assert seen == repos
    assert _reported()


def _dirty(division: str) -> dirty_inspect.DirtyItem:
    return dirty_inspect.DirtyItem(
        division, "/r", f"/r/{division}", "b", " M x", "1 file", 0
    )


def test_dirty_report_reaches_the_other_divisions() -> None:
    _ = _bad_queue("alpha")
    with pytest.raises(divisions.StateReadError):
        _ = dirty_report.report_dirty_items(
            [_dirty("alpha"), _dirty("beta")], scope="panes", now=1.0
        )
    assert len(_titles("beta")) == 1


def test_clear_stale_batch_archives_nothing_while_holds_are_bad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = SimpleNamespace(merge="m1", candidate="m1")
    batch = SimpleNamespace(
        lease=nullcontext,
        pending=lambda: [member],
        tip=lambda: "head",
        result=lambda _: None,
        run=lambda *_: (1, ""),
        target="master",
        repo=tmp_path,
    )
    module = verification_full.verification_batch
    monkeypatch.setattr(
        verification_full, "make_runner", lambda _: lambda _a: CommandResult(0, "")
    )
    monkeypatch.setattr(module, "tracked_batch", lambda *_: batch)
    monkeypatch.setattr(module, "stale_cleanup_targets", lambda *_: (set(), set(), {}))
    monkeypatch.setattr(module, "archive_stale", _unexpected)
    _bad_holds()
    with pytest.raises(divisions.StateReadError):
        _ = verification_full.cmd_clear_stale_batch(tmp_path)


def test_bad_push_holds_file_no_push_brief(monkeypatch: pytest.MonkeyPatch) -> None:
    _bad_holds()
    monkeypatch.setattr(
        dispatch_worktree_target.local_publication,
        "publish",
        lambda *_a, **_k: verification_push.OriginCheck(False, detail="refused"),
    )
    rec = dispatch_worktree_store.DispatchWorktree(
        "d-1", "alpha", "/r", "/r/w", "dispatch/d-1", "abc", "", 1.0
    )
    with pytest.raises(divisions.StateReadError):
        _ = dispatch_worktree_target.push_landed_target(
            rec, ("master", "abc"), lambda _: CommandResult(0, "abc")
        )
    assert _titles("alpha") == []


def test_escalation_to_oversee_counts_as_filed() -> None:
    _ = _bad_queue("alpha")

    def file() -> object:
        return briefs.add_brief(briefs.BriefInput("alpha", "t", "s", "blocker"))

    assert briefs.file_or_escalate("alpha", "Stale q-1", file, "s")
    assert briefs.file_or_escalate("alpha", "Stale q-1", file, "s")
    assert _titles().count("Stale q-1") == 1


def test_escalation_with_both_queues_bad_is_not_filed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(briefs.subprocess, "run", _recording([]))
    _ = _bad_queue("alpha")
    _ = _bad_queue("oversee")

    def file() -> object:
        return briefs.add_brief(briefs.BriefInput("alpha", "t", "s", "blocker"))

    assert not briefs.file_or_escalate("alpha", "Stale q-1", file, "s")


def test_one_damage_alerts_the_operator_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alerts: list[str] = []
    monkeypatch.setattr(briefs.subprocess, "run", _recording(alerts))
    path = _bad_queue("oversee")
    error = divisions.StateReadError(path, "bad")
    briefs.report_unreadable(error)
    briefs.report_unreadable(error)
    assert len(alerts) == 1
    os.utime(path, ns=(1, 1))
    briefs.report_unreadable(error)
    assert len(alerts) == 2


def test_damage_without_a_readable_time_alerts_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alerts: list[str] = []
    monkeypatch.setattr(briefs.subprocess, "run", _recording(alerts))
    briefs.alert_once(tmp_path / "gone", "m")
    briefs.alert_once(tmp_path / "gone", "m")
    assert alerts == ["m"]


def test_held_queue_entry_says_why() -> None:
    _ = _bad_queue("ap")
    row = dispatch_queue_store.QueuedDispatch(
        "q-1", 1.0, "/srv/repo", "Fix it", "investigate", "ap"
    )
    _ = dispatch_queue_store.enqueue(row)
    outcome = dispatch_queue_launch.launch_one(
        dispatch_queue_store.entries()[0], _unexpected, _unexpected, 10.0
    )
    assert outcome == "waiting"
    assert "briefs/ap.json" in dispatch_queue_store.entries()[0].wait_reason


def _row(dispatch: str, division: str) -> dispatch_worktree_store.DispatchWorktree:
    return dispatch_worktree_store.DispatchWorktree(
        dispatch, division, "/a", f"/a/{dispatch}", f"dispatch/{dispatch}", "c", "", 1.0
    )


def test_bad_division_holds_only_its_own_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    merged: list[str] = []

    def group(
        rows: list[dispatch_worktree_store.DispatchWorktree], *_: object
    ) -> list[str]:
        merged.extend(r.dispatch_id for r in rows)
        return []

    monkeypatch.setattr(dispatch_worktree_integration, "integrate_group", group)
    monkeypatch.setattr(
        dispatch_worktree_integration, "has_pending_batch", lambda _: False
    )
    _ = _bad_queue("alpha")
    _ = _bad_queue("gamma")
    rows = [
        _row("d-1", "alpha"),
        _row("d-2", "beta"),
        replace(_row("d-3", "gamma"), status="merged"),
    ]
    _ = dispatch_worktree_integration.integrate_pass(rows, {}, lambda *_: None, None)  # pyright: ignore[reportArgumentType]  # git is not reached
    assert merged == ["d-2", "d-3"]


def test_store_files_are_read_once_per_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[str] = []
    real = divisions.read_json_list_strict

    def read(path: Path) -> list[object]:
        reads.append(path.name)
        return real(path)

    monkeypatch.setattr(divisions, "read_json_list_strict", read)
    monkeypatch.setattr(dispatch_worktree_integration, "integrate_group", lambda *_: [])
    rows = [_row(f"d-{n}", "alpha") for n in range(50)]
    _ = dispatch_worktree_integration.integrate_pass(rows, {}, lambda *_: None, None)  # pyright: ignore[reportArgumentType]  # git is not reached
    assert reads.count("dispatch-worktrees.json") == 1


def test_bad_session_table_stops_a_launch_before_the_pane() -> None:
    state = dispatch_worktree_store.state_root(None)
    path = state / "interactive-sessions.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(BAD, encoding="utf-8")
    with pytest.raises(divisions.StateReadError):
        dispatch_worktree_store.require_launch_state("ap")


def test_bad_file_met_after_the_pane_starts_closes_it_and_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[list[str]] = []
    monkeypatch.setattr(dispatch_launch.dispatch_offload, "start_and_brief", _fail)
    monkeypatch.setattr(
        dispatch_launch.herdr_launch,
        "close_superseded_panes",
        lambda _, panes: closed.append(panes),
    )
    result = dispatch_worker.DispatchResult(
        "d-1", _root(), "ap", "w1", "w1:p1", "investigate", "claude"
    )
    ctx = SimpleNamespace(dispatch_id="d-1")
    opts = SimpleNamespace(hold_reason="")
    started = dispatch_launch._start_worker(opts, ctx, _unexpected, result, ())  # pyright: ignore[reportPrivateUsage, reportArgumentType]  # only the failure path runs
    assert started.error.startswith("d-1: Cannot read state file")
    assert closed == [["w1:p1"]]
    assert _reported()
