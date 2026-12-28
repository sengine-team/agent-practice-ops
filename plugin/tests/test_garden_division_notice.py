"""Garden tells a division only of new finding identities and rising Sprawl fails."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import garden_obsolete, paths, wake
from agent_ops.division_identity import Division
from agent_ops.garden_obsolete import Notices, Observed, identity, tell_division
from agent_ops.garden_scan import GardenScope

if TYPE_CHECKING:
    from collections.abc import Callable

DIV = Division(name="standard-ebooks")
SPRAWL = "se-llm: sprawl {} fail, {} warn"
DETERMINISM = "determinism: mechanical-brief-turns [standard-ebooks | overseer] x{}"


def _scope(day: str = "2026-12-28") -> GardenScope:
    return GardenScope(
        day=day, now=1.0, cutoff=0.0, loaded={}, target=None, repos=(), allowed=None
    )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    bodies: list[str] = []

    def fake_wake(
        _agent: str,
        body: str,
        *,
        division: str | None = None,
        opts: wake.WakeOptions | None = None,
    ) -> wake.WakeResult:
        del division, opts
        bodies.append(body)
        return wake.WakeResult("queued", _agent)

    monkeypatch.setattr(wake, "wake_agent", fake_wake)
    monkeypatch.setattr(wake, "has_notice", lambda *_a: False)
    return bodies


def _tell(lines: list[str], day: str = "2026-12-28") -> bool:
    return tell_division(
        DIV, lines, scope=_scope(day), report=Path("/r.md"), notices=Notices({})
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
    assert data == {"standard-ebooks": {"se-llm: sprawl fail": 669}}
    assert len(sent) == 1


def test_record_keeps_other_divisions(tmp_path: Path) -> None:
    store = Observed(tmp_path)
    store.record("a", ["x 1"], told=True)
    store.record("b", ["y 2"], told=True)
    assert store.changes("a", ["x 5"]) == []
    assert store.changes("b", ["z"]) == ["z"]


def test_route_body_names_count() -> None:
    body = garden_obsolete.route_body(["one"], Path("/r.md"))
    assert body.startswith("Garden: 1 new finding(s)")
