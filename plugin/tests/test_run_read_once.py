"""One failed read of a run record must not free, move or lose a session."""

from __future__ import annotations

import itertools
import os
from typing import TYPE_CHECKING

import pytest
from _hook_helpers import (
    T,
    denied,
    isolate_hook_state,
    new_run,
    pre,
    run_ids,
    session_of,
)
from agent_ops import hook, paths, runs

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.hosts import Host

HOSTS: tuple[Host, ...] = ("claude", "codex", "grok")
_read_saved = runs._read_saved  # pyright: ignore[reportPrivateUsage]  # the one read under test


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = isolate_hook_state(tmp_path, monkeypatch)


class _FailOne:
    """Fail the ``nth`` read of any run record, once."""

    def __init__(self, nth: int) -> None:
        self.left = nth

    def __call__(self, path: Path) -> tuple[dict[str, object] | None, bool]:
        if path.name == "run.json":
            self.left -= 1
            if self.left == 0:
                return None, True
        return _read_saved(path)


def _tool(
    session: str,
    cwd: Path,
    now: float,
    *,
    host: Host = "claude",
    env: dict[str, str] | None = None,
) -> str:
    return pre(
        session,
        cwd,
        now,
        "Bash",
        {"command": "make build"},
        host=host,
        environ=env,
    )


def _fail_each_read(
    monkeypatch: pytest.MonkeyPatch,
    cwd: Path,
    host: Host,
    *,
    paused: bool,
    joining: bool,
) -> int:
    """Fail each read in turn; return how many reads one call was seen to make."""
    for nth in itertools.count(1):
        run = new_run()
        if paused:
            run.status = "paused"
            runs.create_run(run)
        session = f"s-{nth}"
        env = {"AGENT_RUNS_RUN_ID": run.id, "AGENT_RUNS_HOURS": "1"}
        env = env if joining else {}
        if not joining:
            with runs.locked_session(session) as saved:
                saved.run_id = run.id
        before = run_ids()
        fault = _FailOne(nth)
        with monkeypatch.context() as patches:
            patches.setattr(runs, "_read_saved", fault)
            first = _tool(session, cwd, T + 1, host=host, env=env)
        second = _tool(session, cwd, T + 2, host=host, env=env)

        assert run_ids() == before, nth
        assert session_of(session)[0] == run.id, nth
        assert denied(second) is paused, (nth, second)
        assert "cannot be read" not in second, nth
        if paused:
            assert denied(first), nth
        if fault.left > 0:  # the call made fewer reads than this
            return nth - 1
    return 0


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("paused", [True, False])
@pytest.mark.parametrize("joining", [True, False])
def test_each_single_failed_run_read_keeps_the_session_in_its_run(
    *,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: Host,
    paused: bool,
    joining: bool,
) -> None:
    reads = _fail_each_read(monkeypatch, tmp_path, host, paused=paused, joining=joining)
    assert reads > 0


def test_a_record_that_stays_unreadable_is_held_and_told_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []
    monkeypatch.setattr(hook, "send_line", lambda line: told.append(line) is None)
    run = new_run()
    with runs.locked_session("s") as saved:
        saved.run_id = run.id

    def unread(path: Path) -> tuple[dict[str, object] | None, bool]:
        return (None, True) if path.name == "run.json" else _read_saved(path)

    with monkeypatch.context() as patches:
        patches.setattr(runs, "_read_saved", unread)
        replies = [_tool("s", tmp_path, T + n) for n in range(3)]

    assert all("cannot be read" in reply for reply in replies)
    assert not any("owner resumes" in reply for reply in replies)
    assert len(told) == 1
    assert run.id in told[0]
    assert _tool("s", tmp_path, T + 4) == ""


@pytest.mark.parametrize("bound", [True, False])
def test_an_unreadable_run_folder_holds_instead_of_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bound: bool
) -> None:
    told: list[str] = []
    monkeypatch.setattr(hook, "send_line", lambda line: told.append(line) is None)
    run = new_run()
    env = {"AGENT_RUNS_RUN_ID": run.id}
    if bound:
        with runs.locked_session("s") as saved:
            saved.run_id = run.id
    folder = paths.run_dir(run.id)
    folder.chmod(0)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("permissions are not enforced for this user")
        replies = [_tool("s", tmp_path, T + n, env=env) for n in range(3)]
    finally:
        folder.chmod(0o700)

    assert all("cannot be read" in reply for reply in replies)
    assert len(told) == 1
    assert session_of("s")[0] == run.id


def _fail_locked_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the read the hook makes under the run's lock, and only that one."""
    read_any = runs._read_any  # pyright: ignore[reportPrivateUsage]  # that read
    monkeypatch.setattr(
        runs,
        "_read_any",
        lambda path: None if path.name == "run.json" else read_any(path),
    )


def _hold_once(monkeypatch: pytest.MonkeyPatch, cwd: Path, run_id: str) -> None:
    """Bind session ``s`` and hold it on one failed read."""
    with runs.locked_session("s") as saved:
        saved.run_id = run_id
    with monkeypatch.context() as patches:
        _fail_locked_read(patches)
        assert "cannot be read" in _tool("s", cwd, T + 1)
    assert "cannot be read" in str(session_of("s")[1])


def _lose(run_id: str, how: str) -> None:
    record = paths.run_dir(run_id) / "run.json"
    if how == "deleted":
        record.unlink()
    else:
        _ = record.write_text("{", encoding="utf-8")


@pytest.mark.parametrize("how", ["deleted", "damaged"])
def test_a_run_lost_after_a_failed_read_frees_its_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    run = new_run()
    _hold_once(monkeypatch, tmp_path, run.id)
    _lose(run.id, how)

    assert _tool("s", tmp_path, T + 2) == ""
    assert session_of("s") == (None, None)


def _paused_for_no_progress(run_id: str) -> None:
    with runs.locked_session("s") as saved:
        saved.run_id = run_id
        saved.paused_reason = "no-progress"


def test_a_failed_read_keeps_an_earlier_pause_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = new_run()
    run.status = "paused"
    runs.create_run(run)
    _paused_for_no_progress(run.id)
    with monkeypatch.context() as patches:
        _fail_locked_read(patches)
        assert denied(_tool("s", tmp_path, T + 1))

    assert "no-progress" in _tool("s", tmp_path, T + 2)
    assert session_of("s") == (run.id, "no-progress")


@pytest.mark.parametrize("how", ["deleted", "damaged"])
def test_an_earlier_pause_outlasts_a_lost_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    run = new_run()
    _paused_for_no_progress(run.id)
    with monkeypatch.context() as patches:
        _fail_locked_read(patches)
        _ = _tool("s", tmp_path, T + 1)
    _lose(run.id, how)

    assert denied(_tool("s", tmp_path, T + 2))
    assert session_of("s") == (None, "no-progress")
