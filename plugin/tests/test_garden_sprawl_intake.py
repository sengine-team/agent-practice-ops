"""Group Sprawl debt by rule and division without losing older records."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import garden_sprawl_intake, handoffs
from agent_ops.garden_sprawl import RefactorHandoff, RuleDebt

if TYPE_CHECKING:
    from pathlib import Path

NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def _debt(
    root: Path, name: str, *rules: str, redesign_known: bool = True
) -> RefactorHandoff:
    return RefactorHandoff(
        f"garden-sprawl-{name}",
        "low",
        f"Refactor Sprawl debt in {name}",
        "old text",
        root / name,
        tuple(RuleDebt(rule, "low", f"{name} {rule}") for rule in rules),
        redesign_known,
    )


def _queue(*debts: RefactorHandoff, preview: bool = False) -> list[str]:
    found = garden_sprawl_intake.queue(
        [("alpha", debt) for debt in debts], now=NOW, preview=preview
    )
    return [line for _, line in found]


def _legacy(debt: RefactorHandoff) -> str:
    item = handoffs.HandoffInput("alpha", debt.title, debt.message, priority="low")
    return handoffs.add_handoff(item, now=NOW, receipt=debt.dedup_key).id


def _see(item: handoffs.Handoff) -> handoffs.Handoff | None:
    return handoffs.update_handoff(item.id, lambda now: replace(now, delivered=NOW))


def _open() -> list[handoffs.Handoff]:
    return [item for item in handoffs.list_handoffs("alpha") if item.done is None]


def test_each_rule_gets_one_record(tmp_path: Path) -> None:
    lines = _queue(
        _debt(tmp_path, "one", "accepted-debt", "redesign-due"),
        _debt(tmp_path, "two", "accepted-debt"),
    )

    assert len(lines) == len(_open()) == 2
    [accepted] = [item for item in _open() if "accepted-debt" in item.title]
    assert "one accepted-debt" in accepted.message
    assert "two accepted-debt" in accepted.message


def test_preview_writes_nothing(tmp_path: Path) -> None:
    [line] = _queue(_debt(tmp_path, "one", "accepted-debt"), preview=True)

    assert "Sprawl intake candidate for alpha" in line
    assert handoffs.list_handoffs() == []


def test_unlinked_old_path_record_folds_into_the_rule_records(tmp_path: Path) -> None:
    debt = _debt(tmp_path, "one", "accepted-debt")
    old = _legacy(debt)

    _ = _queue(debt)
    [grouped] = _open()
    kept = handoffs.find_handoff(old)

    assert kept is not None
    assert (kept.done, kept.message) == (NOW, "old text")
    assert old in grouped.message

    _ = _queue(_debt(tmp_path, "one", "accepted-debt", "redesign-due"))
    assert len(_open()) == 2


def test_old_record_with_a_run_keeps_its_repository(tmp_path: Path) -> None:
    debt = _debt(tmp_path, "one", "accepted-debt")
    old = _legacy(debt)
    _ = handoffs.link_run(old, "r-demo")

    _ = _queue(debt)

    assert [item.id for item in _open()] == [old]


def test_finished_old_record_stays_silent_even_when_archived(tmp_path: Path) -> None:
    debt = _debt(tmp_path, "one", "accepted-debt")
    old = _legacy(debt)
    _ = handoffs.mark_done(old, now=NOW)

    assert _queue(debt) == []
    assert _open() == []


def test_finished_rule_record_silences_its_repositories_only(tmp_path: Path) -> None:
    _ = _queue(_debt(tmp_path, "one", "accepted-debt"))
    [first] = _open()
    _ = handoffs.mark_done(first.id, now=NOW)

    _ = _queue(
        _debt(tmp_path, "one", "accepted-debt"),
        _debt(tmp_path, "two", "accepted-debt"),
    )

    [second] = _open()
    assert second.id != first.id
    assert "one accepted-debt" not in second.message
    assert "two accepted-debt" in second.message


def test_unread_redesign_report_keeps_the_stored_line(tmp_path: Path) -> None:
    _ = _queue(_debt(tmp_path, "one", "redesign-due"))

    _ = _queue(
        _debt(tmp_path, "one", redesign_known=False),
        _debt(tmp_path, "two", "redesign-due"),
    )

    [item] = _open()
    assert "one redesign-due" in item.message
    assert "two redesign-due" in item.message


@pytest.mark.parametrize("seen", ["delivered", "linked"])
def test_a_new_repo_gets_its_own_record_once_one_is_seen(
    tmp_path: Path, seen: str
) -> None:
    one, two = (_debt(tmp_path, name, "accepted-debt") for name in ("one", "two"))
    _ = _queue(one)
    [first] = _open()
    _ = handoffs.link_run(first.id, "r-demo") if seen == "linked" else _see(first)

    assert len(_queue(one, two)) == 2
    _ = handoffs.mark_done(first.id, now=NOW)
    _ = _queue(one, two)

    [second] = _open()
    assert "two accepted-debt" in second.message
    assert "one accepted-debt" not in second.message


def test_resolved_debt_leaves_the_record(tmp_path: Path) -> None:
    _ = _queue(_debt(tmp_path, "one", "accepted-debt"))
    [seen] = _open()
    _ = _see(seen)
    _ = _queue(_debt(tmp_path, "two", "cap-pressure"))

    _ = _queue(_debt(tmp_path, "one"), _debt(tmp_path, "two"))

    [kept] = _open()
    assert kept.id == seen.id
    assert "one accepted-debt" not in kept.message
    assert "close this handoff" in kept.message


def test_old_record_closes_after_a_partly_failed_filing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    debt = _debt(tmp_path, "one", "accepted-debt", "redesign-due")
    old = _legacy(debt)
    add = handoffs.add_handoff

    def flaky(
        item: handoffs.HandoffInput, *, now: float, receipt: str
    ) -> handoffs.Handoff:
        if "redesign-due" in item.title:
            raise OSError("disk full")
        return add(item, now=now, receipt=receipt)

    monkeypatch.setattr(handoffs, "add_handoff", flaky)
    _ = _queue(debt)
    monkeypatch.setattr(handoffs, "add_handoff", add)
    _ = _queue(debt)

    assert old not in [item.id for item in _open()]
    assert len(_open()) == 2


def test_old_record_waits_for_a_redesign_report(tmp_path: Path) -> None:
    old = _legacy(_debt(tmp_path, "one"))

    _ = _queue(_debt(tmp_path, "one", "accepted-debt", redesign_known=False))

    assert [item.id for item in _open()] == [old]
