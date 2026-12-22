"""Tests for the stuck rules, the undeclared rules and the replays."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops.config import Config
from agent_ops.decide import (
    MAX_TRACKED_AGENTS,
    Decision,
    Event,
    Kind,
    decide,
    loop_wake,
    observe,
    owner_prompt,
    record,
)
from agent_ops.declare import Run, make_run
from agent_ops.progress import RECENT_COMMITS, progress_stamp
from agent_ops.runs import SessionState
from agent_ops.signature import gate_signature

if TYPE_CHECKING:
    from collections.abc import Iterator

FIXTURES = Path(__file__).parent / "fixtures"
DENSE_PEAK = {"pytest@/a": 26, "pytest@/b": 16}  # measured; see the dense SDD test
ENFORCE = Config(default_mode="enforce")
HOUR = 3600.0
BASE = Event(
    kind="tool",
    session_id="s1",
    cwd="/repo",
    tool="Bash",
    input_hash="",
    output_tail="",
    subagent_type="",
    now=0.0,
)


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return tmp_path / "state"


def at(kind: Kind, now: float, **changes: object) -> Event:
    return replace(BASE, kind=kind, now=now, **changes)


def declared(hours: float = 8.0, created: float = 0.0) -> Run:
    return make_run(goal="g", hours=hours, deadline=created + hours * HOUR, now=created)


@dataclass
class Driver:
    """Plays the hook's part: observe, decide, then record the decision."""

    run: Run | None
    cfg: Config = ENFORCE
    session: SessionState | None = None
    stamp: tuple[float, str] = (0.0, "p0")
    marks: int = 0

    def progress(self, now: float) -> None:
        self.marks += 1
        self.stamp = (now, f"p{self.marks}")

    def step(self, event: Event) -> Decision:
        if self.session is None:
            self.session = SessionState(run_id=self.run.id if self.run else None)
        observe(event, self.session, self.run, self.stamp, self.cfg)
        decision = decide(event, self.session, self.run, self.stamp, self.cfg)
        record(decision, self.session, self.run, event.now)
        return decision


def load(name: str) -> dict[str, object]:
    data: object = json.loads((FIXTURES / name).read_text())
    assert isinstance(data, dict)
    return {str(k): v for k, v in data.items()}


def load_replay(name: str) -> dict[str, object]:
    if name != "sdd-307.json":
        return load(name)

    first = load("sdd-307-first.json")
    last = load("sdd-307-last.json")
    assert last.keys() == {"events"}
    first_events = first["events"]
    last_events = last["events"]
    assert isinstance(first_events, list)
    assert isinstance(last_events, list)
    return {**first, "events": first_events + last_events}


Replayed = list[tuple[float, str, str]]


def fixture_events(name: str) -> Replayed:
    """``(t, kind, sig)`` per event; ``sig`` is empty when the fixture has none."""
    raw = load_replay(name)["events"]
    assert isinstance(raw, list)
    found: Replayed = []
    for item in raw:
        assert isinstance(item, dict)
        found.append((float(item["t"]), str(item["kind"]), str(item.get("sig", ""))))
    return found


def replay(
    driver: Driver, events: Replayed, *, gate_failed: bool | None
) -> tuple[float, Decision] | None:
    """Feed fixture events; return the first decision that is not allow.

    Every call carries an outcome, as if seen after it ran. A gate with a
    ``sig`` (codex-31h) uses it as its output and its command key, so equal
    outputs count as the same finished call for the repeat and ping-pong
    rules. A gate without one (sdd-307) is one stable pytest command with one
    stable output, so a steady session shows no false repeat-call.
    """
    for index, (t, kind, sig) in enumerate(events):
        if kind in ("commit", "commit-command"):
            driver.progress(t)
            event = at("tool", t, input_hash=f"commit-{index}", outcome=f"c{index}")
        elif kind == "progress-line":
            driver.progress(t)
            event = at(
                "tool",
                t,
                tool="Write",
                input_hash=f"line-{index}",
                is_write=True,
                outcome=f"line-{index}",
            )
        elif kind == "spawn":
            event = at(
                "subagent",
                t,
                tool="Agent",
                input_hash=f"spawn-{index}",
                outcome=f"spawn-{index}",
            )
        elif kind == "gate":
            event = at(
                "gate",
                t,
                input_hash=sig or "uv run pytest -q",
                output_tail=sig or "12 passed",
                failed=gate_failed,
                gate="" if sig else "pytest",
                outcome=f"gate:{sig or 'uv run pytest -q:12 passed'}",
            )
        else:
            assert kind in ("owner-prompt", "user-message"), kind
            event = at("owner-prompt", t)
        decision = driver.step(event)
        if decision.action != "allow":
            return t, decision
    return None


# ----------------------------------------------------------------- the replays


def test_sdd_307_shards_preserve_original_fixture() -> None:
    """Compare the assembled events and metadata with the original fixture digest."""
    data = load_replay("sdd-307.json")
    serialized = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    assert sha256(serialized).hexdigest() == (
        "cf660a711a8b6178c14a0876f5d9c5c81fa71308cd642d0f2273cf00034c5e1a"
    )


def test_sdd_307_with_commits_never_pauses() -> None:
    events = fixture_events("sdd-307.json")
    assert sum(kind == "spawn" for _, kind, _ in events) == 307
    driver = Driver(declared(hours=72))
    assert replay(driver, events, gate_failed=False) is None
    assert driver.session is not None
    assert driver.session.agents == 307


def test_overnight_replay_no_pause_before_deadline() -> None:
    data = load("overnight-2026-11-22.json")
    deadline = float(str(data["deadline_offset"]))
    end = float(str(data["end_offset"]))
    run = make_run(goal="refactor", hours=deadline / HOUR, deadline=deadline, now=0.0)
    driver = Driver(run)
    events = fixture_events("overnight-2026-11-22.json")
    assert replay(driver, events, gate_failed=None) is None
    assert events[-1][0] == end


def codex_goal() -> Run:
    return make_run(
        goal="goal", hours=12, deadline=12 * HOUR, now=0.0, source="codex-goal"
    )


def test_codex_31h_replay_pauses_within_2h() -> None:
    # Gates replay their sig as output and command key with failed=None. The
    # sigs carry no failure words, so gate-repeat cannot fire; repeat-call and
    # ping-pong are judged on every gate and do not fire either.
    events = fixture_events("codex-31h.json")
    first = replay(Driver(codex_goal()), events, gate_failed=None)
    assert first is not None
    t, decision = first
    assert t < 2 * HOUR
    assert decision.action == "pause"
    assert decision.reason.startswith("No progress for 45 minutes")
    # With the clock rule only logging, the subagent count catches it next.
    quiet = Config(default_mode="enforce", modes={"no-progress": "observe"})
    second = replay(Driver(codex_goal(), quiet), events, gate_failed=None)
    assert second is not None
    t, decision = second
    assert t < 2 * HOUR
    assert decision.reason.startswith("21 subagents started since the last progress")


# --------------------------------------------------------------- single rules


def test_same_gate_signature_three_times_pauses() -> None:
    driver = Driver(declared())
    outputs = [f"FAILED tests/test_a.py::test_x - assert {n} == 4" for n in (1, 2, 3)]
    actions = [
        driver.step(
            at("gate", 10.0 * i, input_hash="pytest", output_tail=out, failed=True)
        ).action
        for i, out in enumerate(outputs)
    ]
    assert actions == ["allow", "allow", "pause"]


def test_reworded_failure_same_signature() -> None:
    first = (
        "2026-11-23T10:01:02Z run 4f3a9c1d\n"
        "/home/a/repo/src/x.py:12: AssertionError\n"
        "FAILED tests/test_a.py::test_x - assert 3 == 4\n1 failed in 0.53s"
    )
    second = (
        "2026-11-24T22:41:09Z run 0b77de2e\n"
        "/tmp/other/src/x.py:40: AssertionError\n"
        "FAILED tests/test_a.py::test_x - assert 15 == 9\n1 failed in 1.20s"
    )
    assert gate_signature(first) == gate_signature(second)
    assert gate_signature(first) != gate_signature(first.replace("Assertion", "Key"))


def test_ping_pong_six_cycles_pauses() -> None:
    driver = Driver(declared())
    actions = [driver.step(result(float(i), "ab"[i % 2])).action for i in range(12)]
    assert actions == ["allow"] * 11 + ["pause"]


def test_three_turns_without_tools_pauses() -> None:
    driver = Driver(declared())
    actions = [driver.step(at("turn-end", float(i))).action for i in range(3)]
    assert actions == ["allow", "allow", "pause"]


def test_deadline_wraps_up_then_ends_after_15m() -> None:
    run = declared(hours=1)
    driver = Driver(run)
    assert driver.step(at("tool", 10.0, input_hash="a")).action == "allow"
    driver.progress(HOUR - 60)
    assert driver.step(at("tool", HOUR - 60, input_hash="p")).action == "allow"
    wrap = driver.step(at("tool", HOUR + 1, input_hash="b"))
    assert wrap.action == "wrap-up"
    assert run.status == "wrapping-up"
    assert driver.step(at("tool", HOUR + 800, input_hash="c")).action == "wrap-up"
    assert driver.step(at("tool", HOUR + 1 + 900, input_hash="d")).action == "end"
    assert run.status == "ended"


def test_undeclared_pauses_after_120m_without_owner() -> None:
    driver = Driver(None)
    assert driver.step(at("tool", 0.0, input_hash="a")).action == "allow"
    assert driver.step(at("tool", 119 * 60.0, input_hash="b")).action == "allow"
    late = driver.step(at("tool", 120 * 60.0 + 1, input_hash="c"))
    assert late.action == "pause"
    assert late.reason == "No owner prompt for 120 minutes."


def test_record_sets_and_clears_paused_at() -> None:
    session = SessionState()
    run = declared()
    record(Decision("pause", reason="r"), session, run, 50.0)
    assert session.paused_at == 50.0
    record(Decision("wrap-up", reason="r"), session, run, 60.0)
    assert session.paused_at is None
    record(Decision("pause", reason="r"), session, run, 70.0)
    record(Decision("end", reason="r"), session, run, 80.0)
    assert session.paused_at is None
    record(Decision("pause", reason="r"), session, run, 90.0)
    owner_prompt(session, run, 95.0)
    assert session.paused_at is None


def test_owner_prompt_resumes() -> None:
    run = declared()
    driver = Driver(run)
    for i in range(3):
        driver.step(at("turn-end", float(i)))
    assert run.status == "paused"
    assert driver.step(at("tool", 5.0, input_hash="x")).action == "pause"
    assert driver.step(at("owner-prompt", 6.0)).action == "allow"
    assert run.status == "running"
    assert driver.session is not None
    assert driver.session.paused_reason is None
    assert driver.step(at("tool", 7.0, input_hash="y")).action == "allow"


def test_paused_allows_report_write_only() -> None:
    run = declared()
    driver = Driver(run)
    for i in range(3):
        driver.step(at("turn-end", float(i)))
    report = driver.step(at("tool", 5.0, tool="Write", is_write=True, path=run.report))
    assert report.action == "allow"
    other = driver.step(at("tool", 6.0, tool="Write", is_write=True, path="/repo/x.py"))
    assert other.action == "pause"
    assert other.allow_paths == [run.report]
    read = driver.step(at("tool", 7.0, tool="Read", is_read=True, path="/repo/x.py"))
    assert read.action == "allow"


def test_gate_runs_per_hour_cap_ignores_progress() -> None:
    driver = Driver(declared())
    actions: list[str] = []
    for i in range(61):
        driver.progress(i * 50.0)
        gate = at("gate", i * 50.0, input_hash=f"g{i}", output_tail="ok", failed=False)
        actions.append(driver.step(gate).action)
    assert actions == ["allow"] * 60 + ["pause"]


def test_three_hour_gate_wait_then_owner_prompt_not_paused() -> None:
    driver = Driver(declared())
    assert (
        driver.step(at("gate", 60.0, input_hash="g", output_tail="ok")).action
        == "allow"
    )
    assert driver.step(at("owner-prompt", 60.0 + 3 * HOUR)).action == "allow"
    assert driver.step(at("tool", 61.0 + 3 * HOUR, input_hash="x")).action == "allow"


def test_gate_streak_resets_when_covered_file_changes() -> None:
    driver = Driver(declared())
    fail = "FAILED tests/test_a.py::test_x"

    def gate(now: float) -> str:
        return driver.step(
            at("gate", now, input_hash="t", output_tail=fail, failed=True)
        ).action

    assert [gate(1.0), gate(2.0)] == ["allow", "allow"]
    edit = at(
        "tool", 3.0, tool="Edit", input_hash="e", is_write=True, path="/repo/a.py"
    )
    assert driver.step(edit).action == "allow"
    assert [gate(4.0), gate(5.0), gate(6.0)] == ["allow", "allow", "pause"]


def test_undeclared_307_with_commits_not_paused_401_paused() -> None:
    driver = Driver(None)
    events = fixture_events("sdd-307.json")
    assert replay(driver, events, gate_failed=False) is None
    start = events[-1][0] + 60
    more = [(start, "owner-prompt", "")] + [
        (start + i, "spawn", "") for i in range(1, 95)
    ]
    first = replay(driver, more, gate_failed=None)
    assert first is not None
    assert driver.session is not None
    assert driver.session.agents == 401
    assert (
        first[1].reason == "This session started 401 subagents, over the limit of 400."
    )


def test_fourth_full_reread_of_big_file_logs_would_pause() -> None:
    driver = Driver(declared())
    decisions = [
        driver.step(
            at(
                "tool",
                float(i),
                tool=tool,
                input_hash=tool,
                is_read=True,
                full_read=True,
                path="/repo/big.py",
                total_lines=2000,
                mtime=5.0,
            )
        )
        for i, tool in enumerate(("Read", "cat", "sed", "head"))
    ]
    assert [d.action for d in decisions] == ["allow"] * 4
    assert [d.would for d in decisions] == [[], [], [], ["reread"]]


def test_observe_mode_logs_instead_of_pausing() -> None:
    driver = Driver(declared(), Config())
    decisions = [driver.step(at("turn-end", float(i))) for i in range(3)]
    assert [d.action for d in decisions] == ["allow"] * 3
    assert decisions[-1].would == ["no-tool-turns"]


def test_repeat_call_four_times_pauses() -> None:
    driver = Driver(None)
    actions = [driver.step(result(float(i), "same")).action for i in range(4)]
    assert actions == ["allow"] * 3 + ["pause"]


def spawn(driver: Driver, now: float, n: int) -> str:
    return driver.step(at("subagent", now, tool="Agent", input_hash=f"a{n}")).action


def test_max_agents_counts_the_whole_run() -> None:
    run = declared(hours=1)
    run.agents_per_item = 1000
    assert run.max_agents == 60
    driver = Driver(run)
    actions = [spawn(driver, float(n), n) for n in range(61)]
    assert actions == ["allow"] * 60 + ["pause"]
    assert driver.step(at("owner-prompt", 100.0)).action == "allow"
    assert spawn(driver, 101.0, 99) == "pause"  # the cap outlives the owner prompt


def test_two_sessions_share_the_run_caps() -> None:
    run = declared(hours=1)
    run.agents_per_item = 1000
    first, second = Driver(run), Driver(run)
    actions = [spawn(first if n % 2 else second, float(n), n) for n in range(61)]
    assert actions == ["allow"] * 60 + ["pause"]
    assert run.agents == 61
    assert first.session is not None
    assert second.session is not None
    assert (first.session.agents, second.session.agents) == (30, 31)


def test_two_sessions_share_the_gate_cap() -> None:
    run = declared()
    first, second = Driver(run), Driver(run)
    actions: list[str] = []
    for n in range(61):
        driver = first if n % 2 else second
        driver.progress(n * 50.0)
        gate = at("gate", n * 50.0, input_hash=f"g{n}", output_tail="ok", gate="pytest")
        actions.append(driver.step(gate).action)
    assert actions == ["allow"] * 60 + ["pause"]


def test_agents_per_item_resets_on_progress() -> None:
    driver = Driver(declared())
    assert [spawn(driver, float(n), n) for n in range(20)] == ["allow"] * 20
    driver.progress(20.0)
    assert [spawn(driver, 20.0 + n, n) for n in range(20)] == ["allow"] * 20
    last = driver.step(at("subagent", 51.0, tool="Agent", input_hash="z"))
    assert last.action == "pause"
    assert last.reason.startswith("21 subagents started since the last progress")


def test_no_progress_before_the_deadline_still_wraps_up_and_ends() -> None:
    run = declared(hours=1)
    driver = Driver(run)
    assert driver.step(at("tool", 50 * 60.0, input_hash="a")).action == "pause"
    assert run.status == "paused"
    wrap = driver.step(at("tool", HOUR + 5, tool="Write", is_write=True, path="/x"))
    assert wrap.action == "wrap-up"
    assert run.status == "wrapping-up"
    assert driver.step(at("tool", HOUR + 5 + 900, input_hash="b")).action == "end"
    assert run.status == "ended"


def test_owner_prompt_keeps_the_gate_streak() -> None:
    driver = Driver(declared())
    fail = "FAILED tests/test_a.py::test_x"

    def gate(now: float) -> str:
        event = at("gate", now, input_hash=f"t{now}", output_tail=fail, failed=True)
        return driver.step(event).action

    assert [gate(1.0), gate(2.0)] == ["allow", "allow"]
    assert driver.step(at("owner-prompt", 3.0)).action == "allow"
    driver.progress(4.0)
    assert gate(5.0) == "pause"


def test_passing_gate_resets_the_streak() -> None:
    driver = Driver(declared())
    fail = "FAILED tests/test_a.py::test_x"
    for now in (1.0, 2.0):
        driver.step(
            at("gate", now, input_hash=f"t{now}", output_tail=fail, failed=True)
        )
    passed = at("gate", 3.0, input_hash="p", output_tail="1 passed", failed=None)
    assert driver.step(passed).action == "allow"
    again = [
        driver.step(
            at("gate", now, input_hash=f"t{now}", output_tail=fail, failed=True)
        ).action
        for now in (4.0, 5.0, 6.0)
    ]
    assert again == ["allow", "allow", "pause"]


def test_writing_docs_or_notes_keeps_the_gate_streak() -> None:
    run = declared()
    run.repos = ["/repo"]
    driver = Driver(run)
    fail = "FAILED tests/test_a.py::test_x"

    def gate(now: float) -> str:
        event = at("gate", now, input_hash=f"t{now}", output_tail=fail, failed=True)
        return driver.step(event).action

    assert [gate(1.0), gate(2.0)] == ["allow", "allow"]
    for n, path in enumerate(
        ("docs/n.md", "/repo/.superpowers/sdd/x/progress.md", "/elsewhere/a.py")
    ):
        write = at(
            "tool", 3.0 + n, tool="Edit", input_hash=path, is_write=True, path=path
        )
        assert driver.step(write).action == "allow"
    assert gate(7.0) == "pause"


def test_observed_deadline_keeps_a_paused_run_paused() -> None:
    run = declared(hours=1)
    cfg = Config(default_mode="enforce", modes={"deadline": "observe"})
    driver = Driver(run, cfg)
    assert driver.step(at("tool", 50 * 60.0, input_hash="a")).action == "pause"
    late = driver.step(at("tool", HOUR + 5, input_hash="b"))
    assert late.action == "pause"
    later = driver.step(at("turn-end", HOUR + 1000))
    assert later.action == "allow"
    assert run.status == "paused"


def test_first_code_commit_after_an_empty_start_is_progress() -> None:
    driver = Driver(declared(), stamp=(0.0, ""))
    assert [spawn(driver, float(n), n) for n in range(20)] == ["allow"] * 20
    driver.progress(30.0)
    assert [spawn(driver, 30.0 + n, n) for n in range(20)] == ["allow"] * 20


# ------------------------------------------------------------ progress stamps


T0 = 1_800_000_000


def git(repo: Path, *args: str, at: int = T0) -> None:
    """Run git in ``repo`` with fixed author and committer dates."""
    date = f"@{at} +0000"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            *args,
        ],
        check=True,
        capture_output=True,
        env={**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date},
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / "a.py").write_text("x = 1\n")
    git(path, "add", "a.py")
    git(path, "commit", "-q", "-m", "first")
    return path


def fingerprint(run: Run, repo: Path) -> str:
    return progress_stamp(run, [str(repo)])[1]


def test_empty_commit_and_progress_touch_are_not_progress(repo: Path) -> None:
    run = declared()
    progress = repo / ".superpowers" / "sdd" / "t" / "progress.md"
    progress.parent.mkdir(parents=True)
    progress.write_text("one\ntwo\n")
    before = fingerprint(run, repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "empty", at=T0 + 10)
    progress.touch()
    (repo / "docs").mkdir()
    (repo / "docs" / "n.md").write_text("note\n")
    git(repo, "add", "docs")
    git(repo, "commit", "-q", "-m", "docs only", at=T0 + 20)
    progress.write_text("one\nTWO\n")  # rewritten, no new lines
    assert fingerprint(run, repo) == before
    (repo / "a.py").write_text("x = 2\n")
    git(repo, "commit", "-q", "-am", "code", at=T0 + 30)
    stamp = progress_stamp(run, [str(repo)])
    assert stamp[1] != before
    assert stamp[0] == T0 + 30


def test_new_progress_lines_are_progress(repo: Path) -> None:
    progress = repo / "notes" / "progress.txt"
    progress.parent.mkdir()
    progress.write_text("one\n")
    run = declared()
    run.progress = [str(progress)]
    before = progress_stamp(run, [str(repo)])
    progress.write_text("one\ntwo\n")
    after = progress_stamp(run, [str(repo)])
    assert after[1] != before[1]
    assert after[0] >= before[0]


def test_shrinking_then_regrowing_a_progress_file_is_not_progress(repo: Path) -> None:
    progress = repo / ".superpowers" / "sdd" / "t" / "progress.md"
    progress.parent.mkdir(parents=True)
    progress.write_text("one\ntwo\nthree\n")
    run = declared()
    before = fingerprint(run, repo)
    progress.write_text("one\n")
    assert fingerprint(run, repo) == before
    progress.write_text("one\ntwo\nfour\n")
    assert fingerprint(run, repo) == before
    progress.write_text("one\ntwo\nfour\nfive\n")
    assert fingerprint(run, repo) != before


def test_missing_or_unreadable_progress_file_keeps_its_mark(repo: Path) -> None:
    progress = repo / ".superpowers" / "sdd" / "t" / "progress.md"
    progress.parent.mkdir(parents=True)
    progress.write_text("one\n")
    run = declared()
    run.progress = [str(progress)]
    before = fingerprint(run, repo)
    progress.chmod(0o000)
    try:
        assert fingerprint(run, repo) == before
    finally:
        progress.chmod(0o644)
    progress.unlink()
    assert fingerprint(run, repo) == before


def test_amend_rebase_and_checkout_are_not_progress(repo: Path) -> None:
    run = declared()
    (repo / "a.py").write_text("x = 2\n")
    git(repo, "commit", "-q", "-am", "code", at=T0 + 50)
    before = fingerprint(run, repo)
    git(repo, "commit", "-q", "--amend", "-m", "reworded", at=T0 + 90)
    assert fingerprint(run, repo) == before
    git(repo, "checkout", "-q", "-b", "old", "HEAD~1", at=T0 + 95)
    assert fingerprint(run, repo) == before
    git(repo, "checkout", "-q", "main")
    git(repo, "rebase", "-q", "--force-rebase", "HEAD~1", at=T0 + 99)
    assert fingerprint(run, repo) == before


def test_git_error_keeps_the_mark(repo: Path) -> None:
    run = declared()
    before = fingerprint(run, repo)
    (repo / ".git").rename(repo / "git-away")
    assert fingerprint(run, repo) == before
    (repo / "git-away").rename(repo / ".git")
    assert fingerprint(run, repo) == before


def test_code_commit_leaving_the_window_keeps_the_mark(repo: Path) -> None:
    run = declared()
    before = fingerprint(run, repo)
    (repo / "docs").mkdir()
    for n in range(RECENT_COMMITS + 2):
        (repo / "docs" / "n.md").write_text(f"{n}\n")
        git(repo, "add", "docs")
        git(repo, "commit", "-q", "-m", f"docs {n}", at=T0 + 100 + n)
    assert fingerprint(run, repo) == before


def test_git_failure_contributes_nothing(tmp_path: Path) -> None:
    assert progress_stamp(declared(), [str(tmp_path / "missing")]) == (0.0, "")


def test_ended_run_stays_ended_past_the_deadline() -> None:
    run = declared(hours=1)
    run.status = "ended"  # ended by ``agent-ops end``, so it never wrapped up
    driver = Driver(run)
    late = driver.step(at("tool", HOUR + 5, input_hash="a"))
    assert late.action == "end"
    assert run.status == "ended"
    stop = driver.step(at("turn-end", HOUR + 2000))
    assert stop.action == "end"
    assert run.status == "ended"


# ------------------------------------------------- final review: call history


def result(now: float, outcome: str, agent: str = "", tool: str = "Bash") -> Event:
    return at(
        "result", now, tool=tool, input_hash=outcome, outcome=outcome, agent_id=agent
    )


def test_parallel_agents_keep_their_own_call_history() -> None:
    driver = Driver(None)
    actions = [
        driver.step(result(float(n), "diff:same", f"a{n}")).action for n in range(8)
    ]
    assert actions == ["allow"] * 8
    main = [driver.step(result(10.0 + n, "diff:same")).action for n in range(4)]
    assert main == ["allow"] * 3 + ["pause"]


def test_call_history_tracks_a_bounded_number_of_agents() -> None:
    driver = Driver(None)
    for n in range(MAX_TRACKED_AGENTS + 10):
        _ = driver.step(result(float(n), f"call-{n}", f"agent-{n}"))
    assert driver.session is not None
    assert len(driver.session.recent_calls) == MAX_TRACKED_AGENTS
    assert f"agent-{MAX_TRACKED_AGENTS + 9}" in driver.session.recent_calls


def test_a_call_before_it_ran_is_not_a_repeat() -> None:
    driver = Driver(declared())
    actions = [
        driver.step(at("tool", float(n), input_hash="same")).action for n in range(6)
    ]
    assert actions == ["allow"] * 6


def test_polling_with_changing_output_is_not_a_repeat() -> None:
    driver = Driver(declared())
    actions = [
        driver.step(result(n * 60.0, f"gh:{n % 2}-{n}")).action for n in range(12)
    ]
    assert actions == ["allow"] * 12


def loop_run() -> Run:
    return make_run(goal="loop", hours=12, deadline=12 * HOUR, now=0.0, source="loop")


def test_loop_wake_restarts_the_clock_and_clears_history_for_loop_runs() -> None:
    driver = Driver(loop_run())
    for n in range(12):  # 4 hours, a wake every 20 minutes, no progress
        now = n * 20 * 60.0
        if n:
            assert driver.session is not None
            loop_wake(driver.session, now)
        assert driver.step(result(now + 1, "check:pending")).action == "allow"
        assert (
            driver.step(result(now + 2, "wake:ok", tool="ScheduleWakeup")).action
            == "allow"
        )
    # A wake is liveness, not progress: the per-item subagent count still holds.
    actions = [spawn(driver, 11 * 20 * 60.0 + 10 + n, n) for n in range(21)]
    assert actions == ["allow"] * 20 + ["pause"]


def test_wake_does_not_restart_the_clock_for_a_declared_run() -> None:
    driver = Driver(declared())
    assert driver.session is None
    driver.session = SessionState()
    loop_wake(driver.session, 40 * 60.0)
    assert driver.step(at("tool", 46 * 60.0, input_hash="x")).action == "pause"


# --------------------------------------------- final review: system turns


def test_system_started_turns_neither_count_nor_reset() -> None:
    driver = Driver(declared())
    assert [driver.step(at("turn-end", float(i))).action for i in range(2)] == [
        "allow"
    ] * 2
    assert driver.session is not None
    driver.session.system_turn = True
    assert [driver.step(at("turn-end", 5.0 + i)).action for i in range(5)] == [
        "allow"
    ] * 5
    assert driver.session.turns_without_tool == 2
    driver.session.system_turn = False
    assert driver.step(at("turn-end", 20.0)).action == "pause"


# --------------------------------------------- final review: owner prompt


def test_owner_prompt_resets_the_per_item_subagent_count() -> None:
    driver = Driver(declared())
    assert [spawn(driver, float(n), n) for n in range(20)] == ["allow"] * 20
    assert driver.step(at("owner-prompt", 50.0)).action == "allow"
    assert [spawn(driver, 51.0 + n, n) for n in range(20)] == ["allow"] * 20
    last = driver.step(at("subagent", 80.0, tool="Agent", input_hash="z"))
    assert last.action == "pause"
    assert last.reason.startswith("21 subagents started since the last progress")


# ----------------------------------------------- final review: gate cap per repo


def test_gate_cap_is_per_gate_per_repo() -> None:
    driver = Driver(declared())
    actions: list[str] = []
    for n in range(100):
        driver.progress(n * 30.0)
        repo = "/a" if n % 2 else "/b"
        gate = at(
            "gate", n * 30.0, output_tail="ok", failed=False, gate="pytest", repo=repo
        )
        actions.append(driver.step(gate).action)
    assert actions == ["allow"] * 100
    for n in range(11):
        driver.progress(3000.0 + n)
        gate = at(
            "gate", 3000.0 + n, output_tail="ok", failed=False, gate="pytest", repo="/a"
        )
        actions.append(driver.step(gate).action)
    assert actions[-1] == "pause"
    assert actions[-2] == "allow"


def dense_parallel_sdd() -> list[tuple[float, Event]]:
    """sdd-307's events plus 3 parallel workers per task running the gate.

    Each of the 307 spawns is a worker (implementer or reviewer) that runs the
    pytest gate 2 or 3 times, 2 minutes apart. Spawns go in threes, one task
    each: the three workers of a task start together, at the time of the
    task's first spawn, and tasks alternate between two repos. The
    orchestrator's own gate runs stay in repo A. Every output differs, as real
    gate runs do.
    """
    timeline: list[tuple[float, Event]] = []
    task_start = 0.0
    for index, (t, kind, _sig) in enumerate(fixture_events("sdd-307.json")):
        if kind == "commit":
            timeline.append(
                (
                    t,
                    at(
                        "tool",
                        t,
                        input_hash=f"commit-{index}",
                        outcome=f"commit-{index}",
                    ),
                )
            )
        elif kind == "owner-prompt":
            timeline.append((t, at("owner-prompt", t)))
        elif kind == "gate":
            timeline.append(
                (
                    t,
                    at(
                        "gate",
                        t,
                        output_tail=f"ok {index}",
                        failed=False,
                        gate="pytest",
                        repo="/a",
                        outcome=f"g{index}",
                    ),
                )
            )
        else:
            timeline.append(
                (t, at("subagent", t, tool="Agent", input_hash=f"s{index}"))
            )
            spawn_no = sum(1 for _, e in timeline if e.kind == "subagent") - 1
            if spawn_no % 3 == 0:
                task_start = t
            repo = "/a" if (spawn_no // 3) % 2 == 0 else "/b"
            for run_no in range(2 + spawn_no % 2):
                when = task_start + 120.0 * (run_no + 1) + 10.0 * (spawn_no % 3)
                gate = at(
                    "gate",
                    when,
                    output_tail=f"ok {index}.{run_no}",
                    failed=False,
                    gate="pytest",
                    repo=repo,
                    agent_id=f"w{index}",
                    outcome=f"w{index}.{run_no}",
                )
                timeline.append((when, gate))
    timeline.sort(key=lambda item: item[0])
    return timeline


def test_dense_parallel_sdd_peak_gate_runs_per_repo() -> None:
    """Measures the busiest hour per gate per repo; the 60/hour cap is the
    owner's call (Ruling Q), so this pins the measured peak, not a verdict."""
    timeline = dense_parallel_sdd()
    assert sum(e.kind == "subagent" for _, e in timeline) == 307
    driver = Driver(declared(hours=72), modes_observe_gate_rate())
    peak: dict[str, int] = {}
    first_rate: float | None = None
    commits = 0
    for t, event in timeline:
        if event.kind == "tool":
            commits += 1
            driver.progress(t)
        decision = driver.step(event)
        assert decision.action == "allow", (t, decision)
        if "gate-rate" in decision.would and first_rate is None:
            first_rate = t
        assert driver.run is not None
        for key, stamps in driver.run.gate_times.items():
            peak[key] = max(peak.get(key, 0), len(stamps))
    assert sorted(peak) == ["pytest@/a", "pytest@/b"]
    assert peak == DENSE_PEAK
    assert (first_rate is not None) is (max(peak.values()) > 60)


def modes_observe_gate_rate() -> Config:
    return Config(default_mode="enforce", modes={"gate-rate": "observe"})


DEFECT_FAIL = "FAILED tests/test_a.py::test_x - assert 3 == 4\n1 failed in 0.5s"


def _defect_loop(
    driver: Driver, tails: list[str], *, edit: str = "/repo/a.py", repo: str = "/repo"
) -> list[Decision]:
    """Run each tail as a failing pytest gate, with one write before every
    run after the first."""
    decisions: list[Decision] = []
    for n, tail in enumerate(tails):
        now = 10.0 * n
        if n and edit:
            write = at(
                "tool",
                now - 5,
                tool="Edit",
                input_hash=f"e{n}",
                is_write=True,
                path=edit,
            )
            driver.step(write)
        gate = at(
            "gate",
            now,
            input_hash=f"g{n}",
            output_tail=tail,
            failed=True,
            gate="pytest",
            repo=repo,
        )
        decisions.append(driver.step(gate))
    return decisions


def test_defect_repeat_fires_through_edits_that_reset_gate_repeat() -> None:
    decisions = _defect_loop(Driver(declared()), [DEFECT_FAIL] * 4)
    assert [d.action for d in decisions] == ["allow", "allow", "allow", "pause"]
    assert all("gate-repeat" not in d.would for d in decisions)
    assert decisions[3].reason.startswith("Defect pytest@/repo:")
    assert "after 4 repair attempts" in decisions[3].reason


def test_defect_repeat_new_evidence_restarts_the_count() -> None:
    driver = Driver(declared())
    second = DEFECT_FAIL + "\nFAILED tests/test_b.py::test_y - assert 1 == 2"
    decisions = _defect_loop(driver, [DEFECT_FAIL, DEFECT_FAIL, second, second])
    assert [d.action for d in decisions] == ["allow"] * 4
    assert driver.session is not None
    assert len(driver.session.defects) == 1  # the first failure line names it
    (entry,) = driver.session.defects.values()
    assert entry[1] == 2


def test_defect_repeat_ignores_reruns_without_edits() -> None:
    driver = Driver(declared(), cfg=Config())
    decisions = _defect_loop(driver, [DEFECT_FAIL] * 4, edit="")
    assert ["defect-repeat" in d.would for d in decisions] == [False] * 4
    assert ["gate-repeat" in d.would for d in decisions] == [False, False, True, True]


def test_defect_repeat_pass_closes_the_defect() -> None:
    driver = Driver(declared())
    _defect_loop(driver, [DEFECT_FAIL, DEFECT_FAIL])
    passed = at(
        "gate",
        25.0,
        input_hash="p",
        output_tail="1 passed",
        failed=False,
        gate="pytest",
        repo="/repo",
    )
    assert driver.step(passed).action == "allow"
    assert driver.session is not None
    assert driver.session.defects == {}
    later = _defect_loop(driver, [DEFECT_FAIL, DEFECT_FAIL])
    assert [d.action for d in later] == ["allow", "allow"]
    (entry,) = driver.session.defects.values()
    assert entry[1] == 2


def test_defect_repeat_keeps_repos_apart() -> None:
    driver = Driver(declared())
    _defect_loop(driver, [DEFECT_FAIL], repo="/a")
    _defect_loop(driver, [DEFECT_FAIL], repo="/b")
    assert driver.session is not None
    assert len(driver.session.defects) == 2


def test_defect_repeat_docs_writes_are_not_repairs() -> None:
    run = declared()
    run.repos = ["/repo"]
    decisions = _defect_loop(Driver(run), [DEFECT_FAIL] * 5, edit="/repo/docs/n.md")
    assert [d.action for d in decisions] == [
        "allow",
        "allow",
        "pause",
        "pause",
        "pause",
    ]
    assert all("defect-repeat" not in d.would for d in decisions)


def test_defect_repeat_memory_keeps_the_newest_eight() -> None:
    driver = Driver(declared())
    names = ["alpha", "beta", "gamma", "delta", "eps", "zeta", "eta", "theta", "iota"]
    _defect_loop(driver, [f"FAILED test_{name}" for name in names])
    assert driver.session is not None
    assert len(driver.session.defects) == 8


def test_defect_repeat_is_observed_by_default() -> None:
    decisions = _defect_loop(Driver(declared(), cfg=Config()), [DEFECT_FAIL] * 4)
    assert decisions[3].action == "allow"
    assert "defect-repeat" in decisions[3].would
