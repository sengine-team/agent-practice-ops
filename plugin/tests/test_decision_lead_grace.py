from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from agent_ops import decision_briefs, decision_lead_grace, division_pause, divisions
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path

NOW = 10_000.0


@pytest.fixture(autouse=True)
def configured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    loaded = divisions.parse_divisions(
        {"agent-practice": {"short": "ap", "repos": [str(tmp_path)]}}
    )
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)


def _row(**extra: object) -> JsonObject:
    base = JsonObject(
        id="b-1",
        source="brief",
        division="agent-practice",
        repo="r",
        title="t",
        summary="Needs review",
        seen=1.0,
        review_notified=True,
        review_notified_at=NOW - 60,
    )
    base.update(extra)
    return base


def _ids(row: JsonObject, now: float = NOW) -> set[str]:
    held = decision_lead_grace.lead_held([row], now)
    return set(decision_briefs.review_revisions([row], held=held))


def test_live_lead_within_grace_holds_the_brief() -> None:
    assert _ids(_row()) == set()


def test_local_disposition_never_reaches_oversee() -> None:
    disposed = _row(local_disposition={"brief": "b-2", "scope": "redesign:x"})
    assert _ids(disposed, now=NOW + 3600) == set()


@pytest.mark.parametrize("marker", ["escalate: oversee", "Escalate: Owner"])
def test_escalate_marker_skips_grace(marker: str) -> None:
    assert _ids(_row(summary=f"Needs review\n{marker}")) == {"b-1"}


def test_paused_lead_skips_grace() -> None:
    _ = division_pause.change(["agent-practice"], pause=True, now=NOW)
    assert _ids(_row()) == {"b-1"}


def test_absent_lead_skips_grace() -> None:
    assert _ids(_row(division="nobody")) == {"b-1"}


def test_grace_expires_after_thirty_minutes() -> None:
    row = _row()
    assert _ids(row, now=NOW - 60 + decision_lead_grace.LEAD_GRACE_S - 1) == set()
    assert _ids(row, now=NOW - 60 + decision_lead_grace.LEAD_GRACE_S) == {"b-1"}


def test_unnotified_or_untimed_rows_are_not_held() -> None:
    assert _ids(_row(review_notified_at=None)) == {"b-1"}
