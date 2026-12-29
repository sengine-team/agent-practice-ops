"""Garden tells a division only of new finding identities and rising Sprawl fails."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import garden_obsolete, paths, wake
from agent_ops.division_identity import Division
from agent_ops.garden_division_findings import FORGET_AFTER, Observed, identity
from agent_ops.garden_obsolete import Notices, tell_division
from agent_ops.garden_scan import GardenScope

if TYPE_CHECKING:
    from collections.abc import Callable

DIV = Division(name="standard-ebooks")
SPRAWL = "se-llm: sprawl {} fail, {} warn"
DETERMINISM = "determinism: mechanical-brief-turns [standard-ebooks | overseer] x{}"


def _scope(day: str = "2026-12-28", now: float = 1.0) -> GardenScope:
    return GardenScope(
        day=day, now=now, cutoff=0.0, loaded={}, target=None, repos=(), allowed=None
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


def _tell(lines: list[str], day: str = "2026-12-28", now: float = 1.0) -> bool:
    return tell_division(
        DIV, lines, scope=_scope(day, now), report=Path("/r.md"), notices=Notices({})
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
    monkeypatch.setattr(
        wake,
        "wake_agent",
        lambda agent, *_a, **_k: wake.WakeResult("failed", agent),
    )
    risen = [SPRAWL.format(672, 489), "doc-drift (x): stale docs x1"]
    assert not _tell(risen)
    monkeypatch.setattr(wake, "wake_agent", real)
    assert _tell(risen)
    assert "669->672 (+3)" in sent[-1]
    assert "doc-drift" in sent[-1]


def test_missing_or_corrupt_state_tells_once(sent: list[str]) -> None:
    store = paths.state_dir() / "garden" / "division-findings.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    _ = store.write_text("{not json", encoding="utf-8")
    assert _tell([SPRAWL.format(669, 489)])
    data: object = json.loads(store.read_text(encoding="utf-8"))
    rows = {"se-llm: sprawl fail": {"fails": 669, "at": 1.0}}
    assert data == {"standard-ebooks": {"generation": 1, "rows": rows}}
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
    row = "unpushed: alpha 2 commits ahead"

    def tell(unpushed: dict[str, str | None]) -> bool:
        lines = [r for r in unpushed.values() if r is not None]
        notices = Notices(unpushed)
        return tell_division(
            DIV, lines, scope=_scope(), report=Path("/r.md"), notices=notices
        )

    assert tell({"alpha": row})
    assert not tell({"alpha": row})
    assert not tell({"alpha": None})
    assert tell({"alpha": row})
    assert len(sent) == 2


def test_record_keeps_other_divisions(tmp_path: Path) -> None:
    first, second = Observed(tmp_path), Observed(tmp_path)
    with first.locked():
        first.record("a", ["x 1"], told=True, now=1.0)
    with second.locked():
        second.record("b", ["y 2"], told=True, now=1.0)
    with first.locked():
        assert first.changes("a", ["x 5"]) == []
        assert first.changes("b", ["z"]) == ["z"]


def test_route_body_names_count() -> None:
    body = garden_obsolete.route_body(["one"], Path("/r.md"))
    assert body.startswith("Garden: 1 new finding(s)")
