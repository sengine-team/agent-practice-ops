"""Tests for run records, session state and session binding."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import paths
from agent_ops.declare import parse_short
from agent_ops.runs import (
    SessionState,
    bind_pending,
    bind_session,
    claim_pending,
    create_run,
    env_run_id,
    locked_run,
    locked_session,
    marker_spent,
    note_new_session,
    record_child,
    remember_marker,
    reset_for_run,
    resolve_session,
    retire_pending,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

NOW = 1_800_000_000.0
SCRIPTS = Path(__file__).parents[1] / "scripts"


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path / "state"


def events() -> list[str]:
    path = paths.events_file()
    if not path.exists():
        return []
    kinds: list[str] = []
    for line in path.read_text().splitlines():
        entry: object = json.loads(line)
        assert isinstance(entry, dict)
        kinds.append(str(entry["kind"]))
    return kinds


def saved_run() -> str:
    run = parse_short("8h goal", NOW)
    create_run(run)
    return run.id


def test_run_round_trips() -> None:
    run_id = saved_run()
    with locked_run(run_id) as run:
        assert run.goal == "goal"
        assert run.id == run_id
    assert oct((paths.run_dir(run_id) / "run.json").stat().st_mode & 0o777) == "0o644"


def test_parallel_agent_increments_not_lost() -> None:
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "from agent_ops.runs import locked_session\n"
        "for _ in range(50):\n"
        "    with locked_session('s1') as s:\n"
        "        s.agents += 1\n"
    )
    procs = [
        subprocess.Popen([sys.executable, "-c", code], env=os.environ) for _ in range(2)
    ]
    assert [p.wait(timeout=60) for p in procs] == [0, 0]
    with locked_session("s1") as session:
        assert session.agents == 100


def test_corrupt_state_stays_paused_until_the_owner() -> None:
    """A damaged record used to reset to the defaults. That dropped a pause and
    the link to the run, so it now starts paused and names the file."""
    with locked_session("s2") as session:
        session.agents = 5
    path = paths.session_file("s2")
    _ = path.write_text("{not json", encoding="utf-8")
    with locked_session("s2") as session:
        assert session.agents == 0
        assert str(path) in (session.paused_reason or "")
        assert session.run_id is None
    assert "state-reset" in events()


@pytest.mark.parametrize("text", ["{not json", "[1]", "", '{"version": 1}'])
def test_damaged_session_rejoins_the_run_that_lists_it(text: str) -> None:
    run = parse_short("8h job", 100.0)
    run.sessions = ["s9"]
    create_run(run)
    path = paths.session_file("s9")
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(text, encoding="utf-8")
    with locked_session("s9") as session:
        assert session.run_id == run.id


def test_old_version_resets() -> None:
    with locked_session("s3") as session:
        session.agents = 5
    _ = paths.session_file("s3").write_text(
        json.dumps({"version": 0, "agents": 5}), encoding="utf-8"
    )
    with locked_session("s3") as session:
        assert session.agents == 0
    assert events() == ["state-reset", "state-reset"]  # first save, then the reset


def test_missing_file_starts_fresh() -> None:
    with locked_session("s4") as session:
        assert session == SessionState()
    assert events() == ["state-reset"]


def fail_after_change(session_id: str) -> None:
    with locked_session(session_id) as session:
        session.agents = 99
        raise RuntimeError


def test_exception_does_not_save() -> None:
    with locked_session("s5") as session:
        session.agents = 1
    with pytest.raises(RuntimeError):
        fail_after_change("s5")
    with locked_session("s5") as session:
        assert session.agents == 1


def test_unsafe_ids_rejected() -> None:
    with pytest.raises(ValueError, match="id"):
        claim_pending("../x", "/w", NOW)


def test_pending_refuses_a_run_that_already_has_a_session() -> None:
    run_id = saved_run()
    with locked_run(run_id) as run:
        bind_pending(run, "/work/a", "tok", now=NOW)
        run.sessions.append("owner")
    assert claim_pending("late", "/work/a", NOW + 5) is None
    assert not (paths.session_file("late")).exists()


def test_retire_pending_removes_only_that_runs_notes() -> None:
    first = saved_run()
    other = parse_short("8h other", NOW)
    create_run(other)
    with locked_run(first) as run:
        bind_pending(run, "/work/a", "tok", now=NOW)
    bind_pending(other, "/work/b", "tok", now=NOW)
    retire_pending(first)
    assert claim_pending("n1", "/work/a", NOW + 1) is None
    assert claim_pending("n2", "/work/b", NOW + 1) == other.id


def test_pending_binds_same_cwd_within_120s() -> None:
    run_id = saved_run()
    with locked_run(run_id) as run:
        bind_pending(run, "/work/a", "tok", now=NOW)
    assert claim_pending("new1", "/work/a", NOW + 119) == run_id
    with locked_session("new1") as session:
        assert session.run_id == run_id
    with locked_run(run_id) as run:
        assert run.sessions == ["new1"]
    assert claim_pending("new2", "/work/a", NOW + 120) is None  # consumed


def test_pending_expires_and_needs_same_cwd() -> None:
    run_id = saved_run()
    with locked_run(run_id) as run:
        bind_pending(run, "/work/a", "tok", now=NOW)
    assert claim_pending("late", "/work/a", NOW + 121) is None
    assert claim_pending("other", "/work/b", NOW + 5) is None


def test_seen_session_never_binds() -> None:
    run_id = saved_run()
    with locked_session("old"):
        pass
    with locked_run(run_id) as run:
        bind_pending(run, "/work/a", "tok", now=NOW)
    assert claim_pending("old", "/work/a", NOW + 5) is None


def test_two_new_sessions_same_cwd_bind_neither() -> None:
    run_id = saved_run()
    with locked_run(run_id) as run:
        bind_pending(run, "/work/a", "tok", now=NOW)
    note_new_session("n1", "/work/a", NOW + 2)
    note_new_session("n2", "/work/a", NOW + 3)
    assert claim_pending("n1", "/work/a", NOW + 4) is None
    assert claim_pending("n2", "/work/a", NOW + 5) is None
    assert events().count("ambiguous-bind") == 2
    assert paths.state_dir().joinpath("pending").exists()


def test_subagent_resolves_to_parent() -> None:
    assert resolve_session("child") == "child"
    record_child("child", "parent")
    record_child("grandchild", "child")
    assert resolve_session("child") == "parent"
    assert resolve_session("grandchild") == "parent"
    assert resolve_session("parent") == "parent"


def test_env_run_id_binds() -> None:
    run_id = saved_run()
    assert env_run_id({"AGENT_RUNS_RUN_ID": run_id}) == run_id
    assert env_run_id({}) is None
    assert env_run_id({"AGENT_RUNS_RUN_ID": ""}) is None
    assert env_run_id({"AGENT_RUNS_RUN_ID": "../evil"}) is None
    bind_session("s9", run_id)
    bind_session("s9", run_id)
    with locked_session("s9") as session:
        assert session.run_id == run_id
    with locked_run(run_id) as run:
        assert run.sessions == ["s9"]


def test_bind_session_unknown_run_creates_nothing() -> None:
    assert bind_session("s10", "r-missing") is False
    assert not paths.run_dir("r-missing").exists()
    assert not paths.session_file("s10").exists()
    assert "unknown-run" in events()


def test_exclusive_bind_refuses_a_run_another_session_holds() -> None:
    run_id = saved_run()
    assert bind_session("first", run_id, exclusive=True) is True
    assert bind_session("first", run_id, exclusive=True) is True  # repeat is safe
    assert bind_session("second", run_id, exclusive=True) is False
    assert not paths.session_file("second").exists()
    with locked_run(run_id) as run:
        assert run.sessions == ["first"]
    assert bind_session("third", run_id) is True  # shared binding is unchanged


def test_known_child_never_claims_or_rivals() -> None:
    run_id = saved_run()
    with locked_run(run_id) as run:
        bind_pending(run, "/work/a", "tok", now=NOW)
    record_child("kid", "parent")
    note_new_session("kid", "/work/a", NOW + 1)
    assert claim_pending("kid", "/work/a", NOW + 2) is None
    assert claim_pending("real", "/work/a", NOW + 3) == run_id


def test_events_file_is_0644_under_restrictive_umask() -> None:
    old = os.umask(0o077)
    try:
        with locked_session("s11"):
            pass
    finally:
        os.umask(old)
    assert oct(paths.events_file().stat().st_mode & 0o777) == "0o644"


def test_session_state_round_trips_progress_fields() -> None:
    with locked_session("s-rt") as session:
        session.first_seen = NOW
        session.last_progress = NOW + 5
        session.progress_fingerprint = "abc"
        session.reads = {"/repo/big.py": [12.5, 3.0]}
        session.tool_in_turn = True
        session.defects = {"pytest@/r:abc": ["e1", 2, True]}
        expected = SessionState(**vars(session))
    with locked_session("s-rt") as again:
        assert again == expected


def test_session_state_from_older_record_gets_defaults() -> None:
    path = paths.session_file("s-old")
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "run_id": None,
                "last_owner_prompt": None,
                "agents": 2,
                "agents_since_progress": 1,
                "recent_calls": [],
                "gate_signatures": [],
                "turns_without_tool": 0,
                "paused_reason": None,
            }
        )
    )
    with locked_session("s-old") as session:
        assert session.agents == 2
        assert session.reads == {}
        assert session.progress_fingerprint == ""
        assert session.defects == {}


def test_session_state_drops_malformed_defects() -> None:
    path = paths.session_file("s-bad")
    path.parent.mkdir(parents=True)
    good = ["e", 1, False]
    bad = {"a": good, "b": ["e", "1", False], "c": ["e", True, False], "d": "x"}
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "run_id": None,
                "last_owner_prompt": None,
                "agents": 0,
                "agents_since_progress": 0,
                "recent_calls": [],
                "gate_signatures": [],
                "turns_without_tool": 0,
                "paused_reason": None,
                "defects": bad,
            }
        )
    )
    with locked_session("s-bad") as session:
        assert session.defects == {"a": good}


def test_binding_a_new_run_clears_defects() -> None:
    session = SessionState(run_id="r1", defects={"k": ["e", 3, False]})
    reset_for_run(session, "r2")
    assert session.defects == {}


def test_run_round_trips_counters_and_older_records_default() -> None:
    run_id = saved_run()
    with locked_run(run_id) as run:
        assert (run.agents, run.gate_times, run.wrap_started) == (0, {}, None)
        run.agents = 7
        run.gate_times = {"pytest": [NOW, NOW + 1]}
        run.wrap_started = NOW + 9
    with locked_run(run_id) as again:
        assert again.agents == 7
        assert again.gate_times == {"pytest": [NOW, NOW + 1]}
        assert again.wrap_started == NOW + 9
    path = paths.run_dir(run_id) / "run.json"
    data = json.loads(path.read_text())
    for key in ("agents", "gate_times", "wrap_started"):
        del data[key]
    path.write_text(json.dumps(data))
    with locked_run(run_id) as old:
        assert old.goal == "goal"
        assert old.agents == 0


DAY = 86400.0


def age_run(run_id: str, days: float) -> None:
    then = time.time() - days * DAY
    os.utime(paths.run_dir(run_id) / "run.json", (then, then))


def ended_run(days: float) -> str:
    run_id = saved_run()
    with locked_run(run_id) as run:
        run.status = "ended"
    age_run(run_id, days)
    return run_id


def kept_markers() -> set[str]:
    data = json.loads((paths.state_dir() / "markers.json").read_text())
    return set(data) - {"version"}


def test_old_ended_coordinator_keys_without_a_session_are_pruned() -> None:
    old, recent, live = ended_run(8), ended_run(6), saved_run()
    remember_marker("coord:/a/s-status.json:old", old)
    remember_marker("coord:/a/s-status.json:recent", recent)
    remember_marker("coord:/a/s-status.json:live", live)
    remember_marker("codex:t1:5", old)
    assert kept_markers() == {
        "coord:/a/s-status.json:recent",
        "coord:/a/s-status.json:live",
        "codex:t1:5",
    }


def test_old_running_coordinator_key_is_pruned() -> None:
    running = saved_run()
    age_run(running, 8)
    fresh = saved_run()
    remember_marker("coord:/a/s-status.json:run", running)
    remember_marker("coord:/a/s-status.json:fresh", fresh)
    remember_marker("codex:t1:5", running)
    assert kept_markers() == {"coord:/a/s-status.json:fresh", "codex:t1:5"}


def test_old_ended_key_stays_while_its_session_file_exists() -> None:
    old = ended_run(8)
    with locked_session("busy"):
        pass
    remember_marker("coord:/a/s-status.json:busy", old)
    remember_marker("coord:/a/s-status.json:gone", old)
    assert kept_markers() == {"coord:/a/s-status.json:busy"}
    paths.session_file("busy").unlink()
    remember_marker("coord:/a/s-status.json:other", saved_run())
    assert kept_markers() == {"coord:/a/s-status.json:other"}


def test_coordinator_key_with_a_missing_run_file_is_kept() -> None:
    remember_marker("coord:/a/s-status.json:lost", "no-such-run")
    remember_marker("coord:/a/s-status.json:next", saved_run())
    assert "coord:/a/s-status.json:lost" in kept_markers()


@pytest.mark.parametrize("damage", ["{", "[1]", "", '{"version": 99}'])
def test_damaged_adoption_markers_adopt_nothing_and_are_not_replaced(
    damage: str,
) -> None:
    remember_marker("goal:a", "r-1")
    path = paths.state_dir() / "markers.json"
    _ = path.write_text(damage, encoding="utf-8")
    assert marker_spent("goal:a")
    remember_marker("goal:b", "r-2")
    assert path.read_text(encoding="utf-8") == damage


def test_missing_adoption_markers_spend_nothing() -> None:
    assert not marker_spent("goal:a")
