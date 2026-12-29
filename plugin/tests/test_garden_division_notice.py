"""Garden tells a division only of new finding identities and rising Sprawl fails."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import garden_obsolete, paths, wake
from agent_ops.division_identity import Division
from agent_ops.garden_division_findings import (
    FORGET_AFTER,
    Observed,
    Scan,
    identity,
)
from agent_ops.garden_obsolete import Notices, tell_division
from agent_ops.garden_scan import GardenScope

if TYPE_CHECKING:
    from collections.abc import Callable

DIV = Division(name="standard-ebooks")
SPRAWL = "se-llm: sprawl {} fail, {} warn"
DETERMINISM = "determinism: mechanical-brief-turns [standard-ebooks | overseer] x{}"


def _scope(
    *, day: str = "2026-12-28", now: float = 1.0, repos: tuple[Path, ...] = ()
) -> GardenScope:
    return GardenScope(
        day=day, now=now, cutoff=0.0, loaded={}, target=None, repos=repos, allowed=None
    )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Bodies the real queue accepted."""
    bodies: list[str] = []
    real = wake.wake_agent

    def spy(
        agent: str,
        body: str,
        *,
        division: str | None = None,
        opts: wake.WakeOptions | None = None,
    ) -> wake.WakeResult:
        result = real(agent, body, division=division, opts=opts)
        if result.outcome == "queued":
            bodies.append(body)
        return result

    monkeypatch.setattr(wake, "wake_agent", spy)
    return bodies


def _tell(
    lines: list[str],
    *,
    day: str = "2026-12-28",
    now: float = 1.0,
    repos: tuple[Path, ...] = (),
) -> bool:
    scope = _scope(day=day, now=now, repos=repos)
    return tell_division(
        DIV, lines, scope=scope, report=Path("/r.md"), notices=Notices({})
    )


def _tell_unpushed(unpushed: dict[str, str | None], now: float = 1.0) -> bool:
    lines = [r for r in unpushed.values() if r is not None]
    return tell_division(
        DIV,
        lines,
        scope=_scope(now=now),
        report=Path("/r.md"),
        notices=Notices(unpushed),
    )


def _checkout(root: Path, name: str) -> Path:
    repo = root / name
    (repo / ".git").mkdir(parents=True)
    return repo


def _fail_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        wake,
        "wake_agent",
        lambda agent, *_a, **_k: wake.WakeResult("failed", agent),
    )


def test_identity_blanks_numbers_and_reads_sprawl_fails() -> None:
    assert identity(SPRAWL.format(669, 489)) == ("se-llm: sprawl fail", 669)
    assert identity(DETERMINISM.format(62)) == (
        identity(DETERMINISM.format(63))[0],
        None,
    )


def test_unchanged_findings_send_once(sent: list[str]) -> None:
    lines = [SPRAWL.format(669, 489), DETERMINISM.format(62)]
    assert _tell(lines)
    assert not _tell(lines)
    assert len(sent) == 1


def test_warning_and_occurrence_churn_send_nothing(sent: list[str]) -> None:
    assert _tell([SPRAWL.format(669, 489), DETERMINISM.format(62)])
    assert not _tell([SPRAWL.format(669, 545), DETERMINISM.format(63)])
    assert not _tell([SPRAWL.format(669, 307), DETERMINISM.format(70)])
    assert len(sent) == 1


def test_fail_rise_sends_delta_and_fall_is_silent(sent: list[str]) -> None:
    assert _tell([SPRAWL.format(669, 489)])
    assert _tell([SPRAWL.format(672, 654)])
    assert "se-llm: sprawl fails 669->672 (+3)" in sent[-1]
    assert not _tell([SPRAWL.format(660, 654)])
    assert _tell([SPRAWL.format(661, 654)])
    assert "se-llm: sprawl fails 660->661 (+1)" in sent[-1]
    assert len(sent) == 3


def test_new_identity_sends_only_itself(sent: list[str]) -> None:
    assert _tell([SPRAWL.format(669, 489)])
    assert _tell([SPRAWL.format(669, 500), "herdr: agy panes missing agent_session x2"])
    assert "herdr: agy panes" in sent[-1]
    assert "se-llm" not in sent[-1]


def test_day_rollover_sends_nothing(sent: list[str]) -> None:
    lines = [SPRAWL.format(669, 489)]
    assert _tell(lines, day="2026-12-28")
    assert not _tell(lines, day="2026-12-29")
    assert len(sent) == 1


def test_failed_queue_retries_new_and_risen(
    monkeypatch: pytest.MonkeyPatch, sent: list[str]
) -> None:
    assert _tell([SPRAWL.format(669, 489)])
    real: Callable[..., wake.WakeResult] = wake.wake_agent
    _fail_queue(monkeypatch)
    row = "unpushed (alpha) master is 2 commits ahead of origin"
    risen = [SPRAWL.format(672, 489), "doc-drift (x): stale docs x1", row]

    def tell() -> bool:
        return tell_division(
            DIV,
            risen,
            scope=_scope(),
            report=Path("/r.md"),
            notices=Notices({"alpha": row}),
        )

    assert not tell()
    monkeypatch.setattr(wake, "wake_agent", real)
    assert tell()
    assert "669->672 (+3)" in sent[-1]
    assert "doc-drift" in sent[-1]
    assert row in sent[-1]


def test_missing_or_corrupt_state_tells_once(sent: list[str]) -> None:
    store = paths.state_dir() / "garden" / "division-findings.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    _ = store.write_text("{not json", encoding="utf-8")
    assert _tell([SPRAWL.format(669, 489)])
    data: object = json.loads(store.read_text(encoding="utf-8"))
    rows = {"se-llm: sprawl fail": {"fails": 669, "at": 1.0}}
    assert data == {"standard-ebooks": {"generation": 2, "rows": rows}}
    assert len(sent) == 1


def test_same_rise_after_fall_is_sent_again(sent: list[str]) -> None:
    assert _tell([SPRAWL.format(669, 489)])
    assert _tell([SPRAWL.format(672, 489)])
    assert not _tell([SPRAWL.format(669, 489)])
    assert _tell([SPRAWL.format(672, 489)])
    assert sent[-1] == sent[-2]
    assert len(sent) == 3


def test_partial_scan_keeps_baseline(sent: list[str]) -> None:
    assert _tell([SPRAWL.format(669, 489), DETERMINISM.format(3)])
    assert not _tell([DETERMINISM.format(4)])
    assert _tell([SPRAWL.format(675, 489), DETERMINISM.format(5)])
    assert "669->675 (+6)" in sent[-1]
    assert DETERMINISM.format(5) not in sent[-1]


def test_identity_forgotten_after_a_week_returns(sent: list[str]) -> None:
    line = ["doc-drift (repo): stale docs x2"]
    assert _tell(line, now=0.0)
    assert not _tell([], now=1.0)
    assert not _tell(line, now=2.0)
    assert not _tell([], now=2.0 + FORGET_AFTER)
    assert _tell(line, now=3.0 + FORGET_AFTER)
    assert len(sent) == 2


def test_names_differing_in_digits_stay_distinct(sent: list[str]) -> None:
    assert _tell(["doc-drift (x-c1): stale docs x2"])
    assert _tell(["doc-drift (x-c1): stale docs x3", "doc-drift (x-c2): stale docs x1"])
    assert "x-c2" in sent[-1]
    assert "x-c1" not in sent[-1]


def test_unpushed_again_is_sent_again(sent: list[str]) -> None:
    row = "unpushed (alpha) master is 2 commits ahead of origin"
    for cycle in (1, 2, 3):
        assert _tell_unpushed({"alpha": row})
        assert not _tell_unpushed({"alpha": row})
        assert not _tell_unpushed({"alpha": None})
        assert len(sent) == cycle


def test_record_keeps_other_divisions(tmp_path: Path) -> None:
    first, second = Observed(tmp_path), Observed(tmp_path)
    with first.locked():
        first.record("a", Scan(["events: x x1"], 1.0), told=True)
    with second.locked():
        second.record("b", Scan(["y"], 1.0), told=True)
    with first.locked():
        assert first.changes("a", ["events: x x5"], now=1.0) == []
        assert first.changes("b", ["z"], now=1.0) == ["z"]


def test_route_body_names_count() -> None:
    body = garden_obsolete.route_body(["one"], Path("/r.md"))
    assert body.startswith("Garden: 1 new finding(s)")


def test_fall_to_zero_resets_the_baseline(tmp_path: Path, sent: list[str]) -> None:
    repos = (_checkout(tmp_path, "se-llm"),)
    assert _tell([SPRAWL.format(5, 0)], repos=repos)
    assert not _tell([], repos=repos)
    assert _tell([SPRAWL.format(2, 0)], repos=repos)
    assert len(sent) == 2


def test_unavailable_check_keeps_the_baseline(tmp_path: Path, sent: list[str]) -> None:
    repos = (_checkout(tmp_path, "se-llm"),)
    assert _tell([SPRAWL.format(5, 0)], repos=repos)
    assert _tell(["se-llm: Sprawl check unavailable (exit 124)"], repos=repos)
    assert not _tell([SPRAWL.format(5, 0)], repos=repos)
    assert len(sent) == 2


def test_expired_row_is_news_again(sent: list[str]) -> None:
    line = ["doc-drift (repo): stale docs x2"]
    assert _tell(line, now=0.0)
    assert _tell(line, now=30 * 86400.0)
    assert len(sent) == 2


def test_expired_row_survives_a_failed_queue(
    monkeypatch: pytest.MonkeyPatch, sent: list[str]
) -> None:
    line = ["doc-drift (repo): stale docs x2"]
    assert _tell(line, now=0.0)
    real: Callable[..., wake.WakeResult] = wake.wake_agent
    _fail_queue(monkeypatch)
    assert not _tell(line, now=30 * 86400.0)
    monkeypatch.setattr(wake, "wake_agent", real)
    assert _tell(line, now=30 * 86400.0 + 1)
    assert len(sent) == 2


@pytest.mark.parametrize(
    ("first", "later"),
    [
        ("events: hook-error x1", "events: hook-error x9"),
        ("ledger (run): merge x1, retry x2", "ledger (run): merge x4, retry x7"),
        (
            'adhoc (r): git x3 "git log" (repo: /r)',
            'adhoc (r): git x8 "git log" (repo: /r)',
        ),
        (DETERMINISM.format(1), DETERMINISM.format(2)),
        (
            "stale decision [d] Pick (id-1, 3d old)",
            "stale decision [d] Pick (id-1, 4d old)",
        ),
        (
            "unpushed (a) master is 2 commits ahead of origin; oldest",
            "unpushed (a) master is 5 commits ahead of origin; oldest",
        ),
        (
            "archives (a) local origin/master abc, 1 ancestors, 2 need review",
            "archives (a) local origin/master abc, 3 ancestors, 4 need review",
        ),
        (
            "ready-idle (d): 2 independent handoff(s) waited over 30m: h-1 (3 more)",
            "ready-idle (d): 4 independent handoff(s) waited over 30m: h-1 (9 more)",
        ),
        (
            "dispatch-worktree: 2 conflict record(s) older than 3d in 1 repo(s), oldest d",
            "dispatch-worktree: 3 conflict record(s) older than 3d in 2 repo(s), oldest d",
        ),
        (
            "providers: 2 old snapshot(s), 1 old agy bundle(s) (12.5 KB)",
            "providers: 3 old snapshot(s), 2 old agy bundle(s) (1.1 MB)",
        ),
        (
            "skills: a/SKILL.md is 23,100 bytes (>22,800; 95% of 24,000)",
            "skills: a/SKILL.md is 23,900 bytes (>22,800; 95% of 24,000)",
        ),
        (
            "loop-health: repeated churn in r:p (reversals=3, conflicts=0, 7d)",
            "loop-health: repeated churn in r:p (reversals=4, conflicts=1, 7d)",
        ),
        (
            "loop-health: TTFF p50=45s p90=1.2h (n=5, 7d)",
            "loop-health: TTFF p50=2.0m p90=1.3h (n=6, 7d)",
        ),
        (
            "cache-efficiency: low hit rate 41.0% (<60%) on claude [r] (12 turns, 1,000 uncached / 2,000 total input)",
            "cache-efficiency: low hit rate 39.5% (<60%) on claude [r] (15 turns, 1,500 uncached / 2,900 total input)",
        ),
        (
            "stall:d-1 no CPU or file progress for 1800s, sampled 5s ago. Inspect.",
            "stall:d-1 no CPU or file progress for 2400s, sampled 9s ago. Inspect.",
        ),
    ],
)
def test_counter_fields_are_blanked(first: str, later: str) -> None:
    assert identity(first) == identity(later)


@pytest.mark.parametrize(
    ("first", "later"),
    [
        ("handoff: stuck [d] h — PR 12 failed", "handoff: stuck [d] h — PR 15 failed"),
        (
            "a: Sprawl check unavailable (exit 1)",
            "a: Sprawl check unavailable (exit 2)",
        ),
        (
            "systemd: failed user unit backup@1.service",
            "systemd: failed user unit backup@2.service",
        ),
    ],
)
def test_other_numbers_stay_distinct(first: str, later: str) -> None:
    assert identity(first) != identity(later)


def test_same_named_repos_combine_counts(sent: list[str]) -> None:
    both = [SPRAWL.format(3, 0), SPRAWL.format(7, 0)]
    assert _tell(both)
    assert not _tell(both)
    assert not _tell(both)
    assert _tell([SPRAWL.format(4, 0), SPRAWL.format(7, 0)])
    assert "se-llm: sprawl fails 10->11 (+1)" in sent[-1]
    assert len(sent) == 2


def test_one_unavailable_twin_keeps_the_total(sent: list[str]) -> None:
    both = [SPRAWL.format(3, 0), SPRAWL.format(7, 0)]
    partial = [SPRAWL.format(3, 0), "se-llm: Sprawl check unavailable (exit 124)"]
    assert _tell(both)
    assert _tell(partial)
    assert not _tell(both)
    assert len(sent) == 2


@pytest.mark.parametrize("damage", ["delete", "corrupt"])
def test_lost_record_does_not_reuse_a_key(damage: str, sent: list[str]) -> None:
    line = [SPRAWL.format(669, 489)]
    assert _tell(line, now=1_000.0)
    store = paths.state_dir() / "garden" / "division-findings.json"
    if damage == "delete":
        store.unlink()
    else:
        _ = store.write_text("{not json", encoding="utf-8")
    assert _tell(line, now=2_000.0)
    assert len(sent) == 2


def _contend(enter: Callable[[], None]) -> tuple[threading.Thread, threading.Event]:
    done = threading.Event()

    def run() -> None:
        enter()
        done.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, done


def test_second_writer_waits_for_the_record_lock(tmp_path: Path) -> None:
    def enter() -> None:
        with Observed(tmp_path).locked():
            pass

    with Observed(tmp_path).locked():
        thread, done = _contend(enter)
        assert not done.wait(0.3)
    thread.join(5)
    assert done.is_set()


def test_overlapping_runs_send_unpushed_once(
    monkeypatch: pytest.MonkeyPatch, sent: list[str]
) -> None:
    alpha = "unpushed (alpha) master is 2 commits ahead of origin"
    beta = "unpushed (beta) master is 3 commits ahead of origin"
    first, second = Notices({"alpha": alpha}), Notices({"alpha": alpha})
    other = Notices({"beta": beta})
    queue: Callable[..., wake.WakeResult] = wake.wake_agent
    started: list[tuple[threading.Thread, threading.Event]] = []

    def tell(notices: Notices, row: str) -> None:
        _ = tell_division(
            DIV, [row], scope=_scope(), report=Path("/r.md"), notices=notices
        )

    def overlap(
        agent: str,
        body: str,
        *,
        division: str | None = None,
        opts: wake.WakeOptions | None = None,
    ) -> wake.WakeResult:
        if not started:
            started.append(_contend(lambda: tell(second, alpha)))
            assert not started[0][1].wait(0.3)
        return queue(agent, body, division=division, opts=opts)

    monkeypatch.setattr(wake, "wake_agent", overlap)
    tell(first, alpha)
    started[0][0].join(5)
    assert started[0][1].is_set()
    assert len(sent) == 1
    other.record(DIV.name, [beta])
    assert Notices({"alpha": alpha, "beta": beta}).untold(DIV.name, [alpha, beta]) == []


def test_stale_instance_keeps_the_other_entry() -> None:
    alpha = "unpushed (alpha) master is 2 commits ahead of origin"
    beta = "unpushed (beta) master is 3 commits ahead of origin"
    both: dict[str, str | None] = {"alpha": alpha, "beta": beta}
    early, late = Notices(both), Notices(both)
    late.record("oversee", [beta])
    early.record("oversee", [alpha])
    assert Notices(both).untold("oversee", [alpha, beta]) == []


def test_a_moved_origin_tip_is_not_a_new_finding() -> None:
    line = "archives ({}) local origin/{} {}, {} ancestors, 2 need review"
    first = identity(line.format("ops", "master", "a" * 40, 1))
    assert identity(line.format("ops", "master", "b" * 40, 3)) == first
    for other in (
        line.format("kit", "master", "a" * 40, 1),
        line.format("ops", "main", "a" * 40, 1),
        line.format("ops", "master", "unknown", 1),
    ):
        assert identity(other) != first
    row = "archive unlanded (ops) refs/archive/x " + "a" * 40
    assert identity(row) != identity(row.replace("a" * 40, "b" * 40))
