"""Tests for the stuck rules, the undeclared rules and the replays."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_runs.config import Config
from agent_runs.decide import Decision, Event, Kind, decide, observe, record
from agent_runs.declare import Run, make_run
from agent_runs.progress import RECENT_COMMITS, progress_stamp
from agent_runs.runs import SessionState
from agent_runs.signature import gate_signature

if TYPE_CHECKING:
    from collections.abc import Iterator

FIXTURES = Path(__file__).parent / "fixtures"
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
        record(decision, self.session, self.run)
        return decision


def load(name: str) -> dict[str, object]:
    data: object = json.loads((FIXTURES / name).read_text())
    assert isinstance(data, dict)
    return {str(k): v for k, v in data.items()}


Replayed = list[tuple[float, str, str]]


def fixture_events(name: str) -> Replayed:
    """``(t, kind, sig)`` per event; ``sig`` is empty when the fixture has none."""
    raw = load(name)["events"]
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

    A gate with a ``sig`` (codex-31h) uses it as both its output and its
    command key, so equal outputs count as the same call for the repeat and
    ping-pong rules. A gate without one (sdd-307) is one stable pytest
    command, so a steady session shows no false repeat-call.
    """
    for index, (t, kind, sig) in enumerate(events):
        if kind in ("commit", "commit-command"):
            driver.progress(t)
            event = at("tool", t, input_hash=f"commit-{index}")
        elif kind == "progress-line":
            driver.progress(t)
            event = at(
                "tool", t, tool="Write", input_hash=f"line-{index}", is_write=True
            )
        elif kind == "spawn":
            event = at("subagent", t, tool="Agent", input_hash=f"spawn-{index}")
        elif kind == "gate":
            event = at(
                "gate",
                t,
                input_hash=sig or "uv run pytest -q",
                output_tail=sig or "12 passed",
                failed=gate_failed,
                gate="" if sig else "pytest",
            )
        else:
            assert kind in ("owner-prompt", "user-message"), kind
            event = at("owner-prompt", t)
        decision = driver.step(event)
        if decision.action != "allow":
            return t, decision
    return None


# ----------------------------------------------------------------- the replays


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
    actions = [
        driver.step(at("tool", float(i), input_hash="ab"[i % 2])).action
        for i in range(12)
    ]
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
    actions = [
        driver.step(at("tool", float(i), input_hash="same")).action for i in range(4)
    ]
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


def test_agents_per_item_resets_only_on_progress() -> None:
    driver = Driver(declared())
    assert [spawn(driver, float(n), n) for n in range(20)] == ["allow"] * 20
    driver.progress(20.0)
    assert [spawn(driver, 20.0 + n, n) for n in range(20)] == ["allow"] * 20
    assert driver.step(at("owner-prompt", 50.0)).action == "allow"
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
    run.status = "ended"  # ended by ``agent-runs end``, so it never wrapped up
    driver = Driver(run)
    late = driver.step(at("tool", HOUR + 5, input_hash="a"))
    assert late.action == "end"
    assert run.status == "ended"
    stop = driver.step(at("turn-end", HOUR + 2000))
    assert stop.action == "end"
    assert run.status == "ended"
