"""A corrupt state file is never read as empty and then saved over."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    chat,
    cli_parallel,
    decision_local,
    decision_queue,
    dispatch_worktree_integration,
    dispatch_worktree_store,
    divisions,
    divisions_hierarchy,
    interactive_store,
    offload_return,
    oversee_sessions,
    pane_tmp,
    preempt_store,
    stop_held,
)

if TYPE_CHECKING:
    from collections.abc import Callable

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


def _self_filed() -> None:
    divisions_hierarchy.mark_self_filed("b-1")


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
        ("self-filed-briefs.json", _self_filed),
    ],
)
@pytest.mark.parametrize("text", [BAD, "", "{}", "[1]"])
def test_writer_refuses_corrupt_file(
    name: str, write: Callable[[], None], text: str
) -> None:
    if name == "self-filed-briefs.json":
        name = divisions_hierarchy._self_filed_path().name  # pyright: ignore[reportPrivateUsage]  # test reads the store name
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
