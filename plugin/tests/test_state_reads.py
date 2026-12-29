"""A corrupt state file is never read as empty and then saved over."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    chat,
    cli,
    cli_parallel,
    codex_hook_incidents_scan,
    decision_local,
    decision_qualification,
    decision_queue,
    desk_cli,
    desk_wake,
    dispatch_queue,
    dispatch_queue_launch,
    dispatch_queue_release,
    dispatch_queue_store,
    dispatch_worker,
    dispatch_worktree_finish,
    dispatch_worktree_integration,
    dispatch_worktree_run,
    dispatch_worktree_store,
    division_commands,
    division_pause,
    divisions,
    divisions_hierarchy,
    executor_recovery,
    interactive_store,
    offload_return,
    offload_return_collect,
    oversee_sessions,
    pane_tmp,
    pipeline_git,
    preempt,
    preempt_resume,
    preempt_store,
    sprawl_grant,
    stop_defer,
    stop_held,
    units,
    verification_push,
)
from agent_ops.commands import CommandResult
from agent_ops.jsontypes import JsonObject
from test_removal_guards import _commit, _git, _nest, _record, _repo

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

BAD = '[{"dispatch_id": "d-1"'


def _bad(path: Path, text: str = BAD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(text, encoding="utf-8")
    return path


def _root() -> Path:
    return divisions.state_path()


def _worktree() -> None:
    dispatch_worktree_store.upsert_record(
        dispatch_worktree_store.DispatchWorktree(
            "d-2", "alpha", "/r", "/r/w", "dispatch/d-2", "abc", "", 1.0
        )
    )


def _remember() -> None:
    offload_return.remember(
        offload_return.RemoteDispatch("d-2", "alpha", "r", "build", "h", "h", "/p")
    )


def _finish() -> None:
    dispatch_worktree_store.finish_records("d-1", "reaped", None)


def _add_brief() -> None:
    _ = briefs.add_brief(briefs.BriefInput("alpha", "t", "s", "info", notify=False))


def _held() -> None:
    _ = stop_held.swap(stop_held.HeldStop("d-1", "alpha", "", "", "", 1.0), None)


def _subject() -> None:
    chat.save_subject(chat.Subject("x", "x", "alpha", "", "", "", 1.0, 1.0))


@pytest.mark.parametrize(
    ("name", "write"),
    [
        ("dispatch-worktrees.json", _worktree),
        ("dispatch-worktrees.json", _finish),
        ("offload-returns.json", _remember),
        ("briefs/alpha.json", _add_brief),
    ],
)
@pytest.mark.parametrize("text", [BAD, "", "{}", "[1]"])
def test_writer_refuses_corrupt_file(
    name: str, write: Callable[[], None], text: str
) -> None:
    path = _bad(_root() / name, text)
    with pytest.raises(divisions.StateReadError):
        write()
    assert path.read_text(encoding="utf-8") == text


def test_writer_refuses_unreadable_file() -> None:
    path = _bad(_root() / "offload-returns.json", "[]")
    path.chmod(0)
    if os.access(path, os.R_OK):
        pytest.skip("permissions are not enforced for this user")
    with pytest.raises(divisions.StateReadError):
        _remember()
    path.chmod(0o600)
    assert path.read_text(encoding="utf-8") == "[]"


def test_writer_treats_missing_file_as_empty() -> None:
    _remember()
    assert [r.dispatch_id for r in offload_return.load()] == ["d-2"]


def test_remember_keeps_rows_it_cannot_decode() -> None:
    path = _bad(_root() / "offload-returns.json", '[{"dispatch_id": "d-old"}]')
    _remember()
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert [r["dispatch_id"] for r in rows] == ["d-old", "d-2"]


def test_stop_hold_reports_instead_of_saving() -> None:
    path = _bad(stop_held.hold_path())
    _held()
    assert path.read_text(encoding="utf-8") == BAD
    assert not stop_held.recheck(lambda _: _unused(), lambda _: False, 1.0)


def _unused() -> object:
    raise AssertionError("Herdr is not needed")


@pytest.mark.parametrize(
    ("name", "write"),
    [
        ("chat-subjects", _subject),
        ("interactive", lambda: interactive_store.record_session(_session())),
    ],
)
def test_other_stores_refuse_corrupt_file(name: str, write: Callable[[], None]) -> None:
    target = (
        chat.subjects_file()
        if name == "chat-subjects"
        else interactive_store.resolve_state_dir(None) / "interactive-sessions.json"
    )
    path = _bad(target)
    with pytest.raises(divisions.StateReadError):
        write()
    assert path.read_text(encoding="utf-8") == BAD


def _session() -> interactive_store.InteractiveSession:
    return interactive_store.InteractiveSession(
        "s", "l", "alpha", "/r", "p1", "a", "r", "m", 1.0, "", None
    )


def test_preemption_store_refuses_corrupt_file() -> None:
    path = _bad(preempt_store.store_path())
    with pytest.raises(divisions.StateReadError):
        _ = preempt_store.pop_matching(lambda _: ())
    assert not preempt_store.bind_dispatch_id("t", "d-1")
    assert path.read_text(encoding="utf-8") == BAD


def test_ancillary_registries_stay_untouched() -> None:
    sessions = _bad(_root() / "oversee-sessions.json")
    oversee_sessions.record_session_start("alpha", "p1")
    registry = _bad(pane_tmp.registry_path(None))
    pane_tmp.register("p1", _root())
    assert sessions.read_text(encoding="utf-8") == BAD
    assert registry.read_text(encoding="utf-8") == BAD


def test_local_disposition_refuses_corrupt_ledger() -> None:
    path = _bad(_root() / "decisions.json")
    with pytest.raises(divisions.StateReadError):
        _ = decision_local.record_local("q", "b", "s")
    assert path.read_text(encoding="utf-8") == BAD


def test_resolve_brief_skips_another_divisions_bad_file() -> None:
    made = briefs.add_brief(
        briefs.BriefInput("beta", "t", "s", "info", notify=False), now=1.0
    )
    _ = _bad(_root() / "briefs" / "alpha.json")
    assert briefs.resolve_brief(made.id) is not None
    with pytest.raises(divisions.StateReadError):
        _ = briefs.resolve_brief("b-missing")


def test_report_unreadable_files_one_blocker() -> None:
    exc = divisions.StateReadError(_root() / "x.json", "bad")
    briefs.report_unreadable(exc)
    briefs.report_unreadable(exc)
    found = briefs.list_briefs("oversee")
    assert [b.severity for b in found] == ["blocker"]


def test_tick_runs_every_step_after_a_bad_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[str] = []

    def fail(*_: object, **__: object) -> list[str]:
        raise divisions.StateReadError(_root() / "offload-returns.json", "bad")

    def preemptions() -> list[str]:
        ran.append("preempt")
        return []

    def integrate() -> list[object]:
        ran.append("integrate")
        return []

    monkeypatch.setattr(cli_parallel.offload_return_collect, "collect", fail)
    monkeypatch.setattr(cli_parallel, "integrate_completed", integrate)
    monkeypatch.setattr(
        cli_parallel.dispatch_queue, "reconcile_preemptions", preemptions
    )
    assert cli_parallel.cmd_tick_dispatches() == 1
    assert ran == ["integrate", "preempt"]
    assert briefs.list_briefs("oversee")


def test_one_repository_bad_file_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def group(
        rows: list[dispatch_worktree_store.DispatchWorktree], *_: object
    ) -> list[str]:
        if rows[0].repo == "/a":
            raise divisions.StateReadError(_root() / "briefs" / "a.json", "bad")
        seen.append(rows[0].repo)
        return []

    monkeypatch.setattr(dispatch_worktree_integration, "integrate_group", group)
    base = dispatch_worktree_store.DispatchWorktree(
        "d-1", "alpha", "/a", "/a/w", "dispatch/d-1", "abc", "", 1.0
    )
    rows = [base, replace(base, dispatch_id="d-2", repo="/b")]
    assert not dispatch_worktree_integration.integrate_pass(rows, {}, None, None)
    assert seen == ["/b"]
    assert asdict(base)["repo"] == "/a"


def test_notices_skip_a_bad_state_file_and_still_flush(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []

    def notify(notices: list[object]) -> None:
        calls.append(len(notices))
        if notices:
            raise divisions.StateReadError(_root() / "notices.json", "bad")

    result = dispatch_worktree_store.IntegrateResult(
        "d-1",
        "pending",
        "dispatch/d-1",
        "/r",
        brief_id="b-1",
        detail="gate brief b-1 records another commit",
        division="alpha",
    )
    monkeypatch.setattr(cli_parallel.offload_return_collect, "collect", list)
    monkeypatch.setattr(cli_parallel, "integrate_completed", lambda: [result])
    monkeypatch.setattr(cli_parallel, "_ack_merged_notices", lambda: None)
    monkeypatch.setattr(cli_parallel.desk_cli, "notify_outcomes", notify)
    monkeypatch.setattr(cli_parallel.dispatch_queue, "reconcile_preemptions", list)
    assert cli_parallel.cmd_tick_dispatches() == 1
    assert calls == [1, 0]


def test_decision_tick_keeps_a_bad_watermark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _bad(_root() / "decision-scan-notice.json")
    monkeypatch.setattr(decision_queue.decision_scan, "collect", lambda *_a, **_k: None)
    with pytest.raises(divisions.StateReadError):
        _ = decision_queue.tick(1.0)
    assert path.read_text(encoding="utf-8") == BAD


def test_atomic_write_syncs_file_and_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[bool] = []
    real = os.fsync

    def record(fd: int) -> None:
        synced.append(Path(f"/proc/self/fd/{fd}").is_dir())
        real(fd)

    monkeypatch.setattr(os, "fsync", record)
    divisions.atomic_write(tmp_path / "x.json", "[]")
    assert synced == [False, True]


# Added after review: what each action leaves behind when a file is bad.


def _herdr(_: object) -> CommandResult:
    return CommandResult(1, "", "herdr is not available")


def _bad_brief_file(division: str = "ap") -> Path:
    return _bad(_root() / "briefs" / f"{division}.json")


def _titles(division: str = "oversee") -> list[str]:
    return [b.title for b in briefs.list_briefs(division)]


def _queued(**extra: str) -> dispatch_queue_store.QueuedDispatch:
    return replace(
        dispatch_queue_store.QueuedDispatch(
            "q-1", 1.0, "/srv/repo", "Fix it", "investigate", "ap"
        ),
        **extra,
    )


def _refused(
    opts: dispatch_worker.DispatchOptions,
    _: dispatch_queue_store.QueuedDispatch,
    *,
    error: str = "boom",
) -> dispatch_worker.DispatchResult:
    return dispatch_worker.DispatchResult(
        "ao-x",
        Path(opts.repo),
        opts.division,
        "w1",
        "",
        opts.mode,
        opts.kind,
        error=error,
    )


def _launch(
    launch: Callable[..., dispatch_worker.DispatchResult],
    *,
    release: dispatch_queue_release.Release | None = None,
) -> str:
    _ = dispatch_queue_store.enqueue(_queued())
    return dispatch_queue_launch.launch_one(
        dispatch_queue_store.entries()[0],
        lambda *_: dispatch_worker.herdr_launch.PermSpec("default", "x"),
        launch,
        10.0,
        release=release,
    )


def test_state_read_error_is_not_caught_by_older_handlers() -> None:
    assert not issubclass(divisions.StateReadError, (OSError, ValueError))


def test_repeated_report_matches_the_file_and_advises_repair_first() -> None:
    briefs.report_unreadable(divisions.StateReadError(_root() / "x.json", "one"))
    briefs.report_unreadable(divisions.StateReadError(_root() / "x.json", "two"))
    (found,) = briefs.list_briefs("oversee")
    assert found.summary.index("Repair") < found.summary.index("Move it aside")


def test_bad_oversee_queue_alerts_outside_the_brief_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alerts: list[str] = []
    monkeypatch.setattr(
        briefs.subprocess, "run", lambda command, **_: alerts.append(command[-1])
    )
    path = _bad_brief_file("oversee")
    briefs.report_unreadable(divisions.StateReadError(path, "bad"))
    assert len(alerts) == 1
    assert path.read_text(encoding="utf-8") == BAD


def test_brief_writers_keep_unknown_rows_and_fields() -> None:
    made = briefs.add_brief(
        briefs.BriefInput("alpha", "t", "s", "info", notify=False), now=1.0
    )
    path = _root() / "briefs" / "alpha.json"
    rows = [{**made.to_dict(), "dashboard_closure_request": "k"}, {"new": "kind"}]
    _ = path.write_text(json.dumps(rows), encoding="utf-8")
    _ = briefs.add_brief(briefs.BriefInput("alpha", "u", "s", "info", notify=False))
    _ = briefs.resolve_brief(made.id)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert {"new": "kind"} in saved
    (old,) = [r for r in saved if r.get("id") == made.id]
    assert old["dashboard_closure_request"] == "k"
    assert old["resolved"]


def _locks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the brief queue locks held whenever a report is filed."""
    held: list[str] = []
    under: list[str] = []
    real = divisions.file_lock
    report = briefs.report_unreadable

    @contextmanager
    def lock(path: Path) -> Generator[None]:
        with real(path):
            held.append(path.name)
            try:
                yield
            finally:
                _ = held.pop()

    def check(exc: divisions.StateReadError) -> None:
        under.extend(held)
        if not held:  # filing under the lock would wait on itself forever
            report(exc)

    monkeypatch.setattr(divisions, "file_lock", lock)
    monkeypatch.setattr(briefs, "report_unreadable", check)
    return under


def test_reconcile_reports_after_releasing_the_queue_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    under = _locks(monkeypatch)
    _ = _bad_brief_file("oversee")
    monkeypatch.setattr(
        division_commands.brief_list_view,
        "reconcile_apply_ids",
        lambda *_: {"oversee": ["b-1"]},
    )
    monkeypatch.setattr(
        division_commands.brief_list_view,
        "format_reconcile_apply",
        lambda *_a, **_k: "",
    )
    assert not division_commands.apply_reconcile([], None, json_out=False)  # pyright: ignore[reportArgumentType]  # the evidence is faked away
    assert not under


def test_stop_hold_reports_after_releasing_its_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    under = _locks(monkeypatch)
    _ = _bad(stop_held.hold_path())
    _held()
    assert not stop_held.recheck(_herdr, lambda _: False, 1.0)
    assert not under
    assert _titles()


def _stopped(division: str, dispatch: str) -> stop_held.HeldStop:
    return stop_held.HeldStop(dispatch, division, "", "", "", "", 1.0)


def test_held_notice_is_kept_when_it_cannot_be_filed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = _stopped("ap", "d-1")
    assert stop_held.swap(item, item)
    monkeypatch.setattr(stop_defer, "background_reason", lambda *_a, **_k: "")
    monkeypatch.setattr(stop_defer, "_stopping", lambda *_a: item)
    _ = _bad_brief_file()
    env = {**item.notice_env, "AGENT_OPS_REPO": "r"}
    assert stop_defer.on_stop({}, env, 2.0, herdr=_herdr) is None
    assert [i.dispatch_id for i in stop_held.load(stop_held.hold_path())] == ["d-1"]
    assert _titles()


def test_one_bad_division_does_not_stop_other_held_notices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for item in (_stopped("ap", "d-1"), _stopped("beta", "d-2")):
        assert stop_held.swap(item, item)
    monkeypatch.setattr(stop_held, "_still_held", lambda *_: False)
    _ = _bad_brief_file()
    lines = stop_held.recheck(_herdr, lambda _: False, 2.0)
    assert lines == ["filed held stop notice for d-2"]
    assert [i.dispatch_id for i in stop_held.load(stop_held.hold_path())] == ["d-1"]


def test_bad_self_filed_marker_does_not_fail_the_filing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _bad(divisions_hierarchy._self_filed_path())  # pyright: ignore[reportPrivateUsage]  # test damages the store
    monkeypatch.setattr(desk_cli.desk_wake, "is_own_lead", lambda *_: True)
    monkeypatch.setattr(divisions, "is_chat_session", lambda _: False)
    desk_cli._wake_for_brief("alpha", "brief b-1 [info] alpha: t")  # pyright: ignore[reportPrivateUsage]  # the notice hook
    assert path.read_text(encoding="utf-8") == BAD


def test_queue_waits_while_a_file_it_needs_is_bad() -> None:
    _ = _bad_brief_file()
    started: list[str] = []

    def launch(
        opts: dispatch_worker.DispatchOptions,
        row: dispatch_queue_store.QueuedDispatch,
    ) -> dispatch_worker.DispatchResult:
        started.append(row.id)
        return _refused(opts, row)

    assert _launch(launch) == "waiting"
    assert not started
    assert not dispatch_queue_store.entries()[0].launching_pid


def test_interrupted_release_frees_its_claim_when_the_brief_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dispatch_queue_release.Release, "permits", lambda *_: True)

    def launch(
        opts: dispatch_worker.DispatchOptions,
        row: dispatch_queue_store.QueuedDispatch,
    ) -> dispatch_worker.DispatchResult:
        _ = _bad_brief_file()
        return _refused(opts, row)

    release = dispatch_queue_release.Release(_queued(), "b-1")
    assert _launch(launch, release=release) == "failed"
    assert not dispatch_queue_store.entries()[0].launching_pid
    assert "Check interrupted single launch q-1" in _titles()


def test_failed_launch_is_filed_before_a_bad_ledger_is_read() -> None:
    def launch(
        opts: dispatch_worker.DispatchOptions,
        row: dispatch_queue_store.QueuedDispatch,
    ) -> dispatch_worker.DispatchResult:
        _ = _bad(preempt_store.store_path())
        return _refused(opts, row)

    assert _launch(launch) == "failed"
    assert _titles("ap") == ["Queued dispatch q-1 failed"]


def test_failed_launch_reaches_oversee_when_the_division_file_breaks() -> None:
    def launch(
        opts: dispatch_worker.DispatchOptions,
        row: dispatch_queue_store.QueuedDispatch,
    ) -> dispatch_worker.DispatchResult:
        _ = _bad_brief_file()
        return _refused(opts, row)

    assert _launch(launch) == "failed"
    assert "Queued dispatch q-1 failed" in _titles()


def test_launch_that_meets_a_bad_file_is_reported() -> None:
    def launch(*_: object) -> dispatch_worker.DispatchResult:
        raise divisions.StateReadError(_root() / "x.json", "bad")

    assert _launch(launch) == "failed"
    assert "Unreadable state file agent-ops/x.json" in _titles()


def test_drain_and_long_waits_survive_bad_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(**_: object) -> object:
        raise divisions.StateReadError(_root() / "preemptions.json", "bad")

    monkeypatch.setattr(dispatch_queue.preempt, "reconcile_completed", fail)
    _ = _bad_brief_file()
    _ = dispatch_queue_store.enqueue(replace(_queued(), launching_pid=os.getpid()))
    _ = dispatch_queue_store.enqueue(replace(_queued(), id="q-2"))
    monkeypatch.setattr(dispatch_queue, "_drain_rows", lambda *_: _drained())
    done = dispatch_queue.drain(
        lambda *_: dispatch_worker.herdr_launch.PermSpec("default", "x"), now=1e9
    )
    assert done.waiting == 2


def _drained() -> dict[str, list[str]]:
    return {"started": [], "failed": []}


@pytest.mark.parametrize("name", ["dispatch-worktrees.json", "offload-returns.json"])
def test_collect_files_nothing_while_a_store_is_bad(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _remember()
    _ = _bad(_root() / name, "[1]")

    def fail(*_: object, **__: object) -> object:
        raise AssertionError("nothing may be collected")

    monkeypatch.setattr(offload_return_collect, "collectable", fail)
    assert offload_return_collect.collect() == []
    assert _titles()


def test_relayed_ids_are_saved_before_a_later_failure() -> None:
    _remember()
    (rec,) = offload_return.load()
    good = briefs.BriefInput("alpha", "r", "s", "info", run_id="d-2", notify=False)
    first = briefs.add_brief(good, state_dir=_root() / "remote", now=1.0)
    rows = [
        first.to_dict(),
        {**first.to_dict(), "id": "b-2", "division": "beta", "created": 2.0},
    ]
    _ = _bad_brief_file("beta")

    def ssh(_: object) -> CommandResult:
        return CommandResult(0, json.dumps(rows))

    with pytest.raises(divisions.StateReadError):
        _ = offload_return_collect.relay_briefs(rec, ssh)
    assert offload_return.load()[0].relayed == (first.id,)


def test_one_bad_record_does_not_stop_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for did, division in (("d-1", "alpha"), ("d-2", "beta")):
        offload_return.remember(
            offload_return.RemoteDispatch(did, division, "r", "build", "h", "h", "/p")
        )
    seen: list[str] = []

    def one(
        rec: offload_return.RemoteDispatch, *_: object
    ) -> tuple[offload_return.RemoteDispatch, str]:
        seen.append(rec.dispatch_id)
        return rec, ""

    monkeypatch.setattr(offload_return_collect, "_collect_one", one)
    _ = _bad_brief_file("alpha")
    assert offload_return_collect.collect() == []
    assert seen == ["d-2"]


@pytest.mark.parametrize(
    "name",
    ["preemptions.json", division_pause.STORE, "preempted-divisions.json"],
)
def test_preemption_changes_nothing_while_a_store_is_bad(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed: list[object] = []
    monkeypatch.setattr(division_pause, "change", lambda *a, **_k: changed.append(a))
    path = _bad(_root() / name)
    with pytest.raises(divisions.StateReadError):
        _ = preempt.preempt_below(preempt.PreemptOptions(below="high", now=1.0))
    assert not changed
    assert path.read_text(encoding="utf-8") == BAD


def test_resume_keeps_the_record_while_a_pause_store_is_bad() -> None:
    record = preempt_store.PreemptionRecord(
        "p-1", "high", 0, "r", 1.0, divisions=("ap",)
    )
    _ = preempt_store.append_record(record)
    _ = _bad(_root() / "preempted-divisions.json")
    with pytest.raises(divisions.StateReadError):
        _ = preempt_resume.resume_preempted(now=2.0)
    with pytest.raises(divisions.StateReadError):
        _ = preempt_resume.reconcile_completed(now=2.0, queued_ids=())
    assert [r.id for r in preempt_store.load_records()] == ["p-1"]


def test_launch_and_cleanup_preflight_reads_every_store() -> None:
    dispatch_worktree_store.require_launch_state("ap")
    path = _bad_brief_file()
    with pytest.raises(divisions.StateReadError):
        dispatch_worktree_store.require_launch_state("ap")
    path.unlink()
    for name in ("dispatch-worktrees.json", "offload-returns.json"):
        bad = _bad(_root() / name)
        with pytest.raises(divisions.StateReadError):
            dispatch_worktree_store.require_launch_state("ap")
        bad.unlink()


def test_integration_does_not_start_with_a_bad_division_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_: object) -> list[str]:
        raise AssertionError("nothing may be merged")

    monkeypatch.setattr(dispatch_worktree_integration, "integrate_group", fail)
    _ = _bad_brief_file("alpha")
    row = dispatch_worktree_store.DispatchWorktree(
        "d-1", "alpha", "/a", "/a/w", "dispatch/d-1", "abc", "", 1.0
    )
    assert not dispatch_worktree_integration.integrate_pass([row], {}, None, None)
    assert _titles()


def test_run_registration_reports_and_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    runs = [
        SimpleNamespace(id=key, status="running", units_repo="/r", deadline=9.0)
        for key in ("r-1", "r-2")
    ]

    def register(_: object, run_id: str, __: float) -> None:
        seen.append(run_id)
        raise divisions.StateReadError(_root() / "x.json", "bad")

    monkeypatch.setattr(dispatch_worktree_run, "all_runs", lambda: runs)
    monkeypatch.setattr(
        dispatch_worktree_run.division_pause, "unpaused", lambda found: found
    )
    monkeypatch.setattr(dispatch_worktree_run, "register_completed_run", register)
    dispatch_worktree_run.register_ready_runs(1.0)
    assert seen == ["r-1", "r-2"]
    assert _titles()


def test_cli_reports_a_bad_file(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> int:
        raise divisions.StateReadError(_root() / "x.json", "bad")

    monkeypatch.setitem(cli._COMMANDS, "divisions", fail)  # pyright: ignore[reportPrivateUsage]  # inject a failing command
    assert cli.main(["divisions"]) == 1
    assert _titles()


def test_desk_wake_returns_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_: object) -> str:
        raise divisions.StateReadError(_root() / "x.json", "bad")

    monkeypatch.setattr(desk_wake, "_wake_locked", fail)
    out = desk_wake.wake_division(
        "alpha", "r", runner=_herdr, configured={"alpha": divisions.Division("alpha")}
    )
    assert out != "woken"


def _incidents() -> None:
    codex_hook_incidents_scan._persist(  # pyright: ignore[reportPrivateUsage]  # the store's only writer
        codex_hook_incidents_scan._Batch([], {}, {}, {}),  # pyright: ignore[reportPrivateUsage]  # empty scan
        {},
        _root(),
        "g",
        now=1.0,
    )


def _qualify() -> None:
    records = decision_qualification.decision_records
    given = JsonObject(basis="owner-choice")
    given.update(dict.fromkeys(records.PROVENANCE_FIELDS, "x"))
    given["basis"] = "owner-choice"
    _ = decision_qualification.record_qualification("b-1", given, ())


def _notice_state() -> None:
    _ = desk_wake.load_notice_state(_root() / "notices.json")


def _recover() -> None:
    _ = executor_recovery.scan(lambda _: CommandResult(0, "[]"), _root(), now=1.0)


def _grant() -> None:
    sprawl_grant._record_grant({"a": 1})  # pyright: ignore[reportPrivateUsage]  # the store's only writer


def _push_hold() -> None:
    _ = verification_push.record_push_hold(
        verification_push.PushHold("/r", "master", "abc", "d")
    )


def _clear_push_hold() -> None:
    _ = verification_push.clear_push_hold("/r", "master")


def _pause() -> None:
    _ = division_pause.change(["alpha"], pause=True, now=1.0)


def _unit_done() -> None:
    units.record_done("r-1", "u-1", ["true"], 1.0)


@pytest.mark.parametrize(
    ("path", "write"),
    [
        (lambda: _root() / "codex-hook-incidents.json", _incidents),
        (decision_qualification.decision_records.path_for_decisions, _qualify),
        (lambda: _root() / "notices.json", _notice_state),
        (lambda: _root() / executor_recovery.RECOVERY_STORE, _recover),
        (lambda: _root() / "sprawl-approvals.json", _grant),
        (lambda: verification_push._holds_path(None), _push_hold),  # pyright: ignore[reportPrivateUsage]  # test reads the store name
        (lambda: verification_push._holds_path(None), _clear_push_hold),  # pyright: ignore[reportPrivateUsage]  # test reads the store name
        (lambda: _root() / division_pause.STORE, _pause),
        (lambda: units.done_path("r-1"), _unit_done),
    ],
)
def test_more_writers_refuse_a_corrupt_file(
    path: Callable[[], Path],
    write: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(executor_recovery, "rows_for", lambda *_: [])
    bad = _bad(path())
    with pytest.raises(divisions.StateReadError):
        write()
    assert bad.read_text(encoding="utf-8") == BAD


def test_kept_tree_is_reported_even_when_its_division_file_is_bad(
    tmp_path: Path,
) -> None:
    repo, tree = _repo(tmp_path)
    rec = _record(repo, tree, _root())
    _ = _nest(tree)
    _ = _bad_brief_file()
    assert dispatch_worktree_finish.keeps_nested_tree(rec, None)
    assert any(title.startswith("Worktree kept") for title in _titles())


def test_pipeline_land_reads_every_file_before_it_merges(tmp_path: Path) -> None:
    repo, tree = _repo(tmp_path)
    rec = _record(repo, tree, _root())
    oid = _commit(tree)
    _ = _bad_brief_file()
    opts = pipeline_git.LandOptions(oid, "master", local_only=True)
    with pytest.raises(divisions.StateReadError):
        _ = pipeline_git.fast_forward_land(rec, opts)
    assert _git(repo, "rev-parse", "master") != oid
