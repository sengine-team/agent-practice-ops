"""Filing-time dedupe: a refiled cause updates its open match instead of adding."""

from __future__ import annotations

import re
from dataclasses import replace

from agent_ops import briefs, cli, handoffs
from agent_ops.consolidate_cli import refile_handoff
from agent_ops.consolidate_keys import handoff_key

DIV = "agent-practice"


def _add(title: str, summary: str, *extra: str) -> int:
    argv = ["brief", "add", "--division", DIV, "--title", title, "--summary", summary]
    return cli.main([*argv, "--severity", "info", "--repo", "/r", *extra])


def _file(title: str, summary: str, *extra: str) -> briefs.Brief:
    """File through the CLI gate and return the newest open brief."""
    assert _add(title, summary, *extra) == 0
    return max(_open_briefs(), key=lambda b: b.created)


def _open_briefs() -> list[briefs.Brief]:
    return briefs.list_briefs(DIV)


def _handoff(title: str, message: str) -> handoffs.HandoffInput:
    return handoffs.HandoffInput(DIV, title, message, "/r", "", False, "", None)


def _queue(item: handoffs.HandoffInput, now: float) -> handoffs.Handoff:
    return handoffs.add_handoff(item, now=now, refile=refile_handoff)


def _open_handoffs() -> list[handoffs.Handoff]:
    return [h for h in handoffs.list_handoffs(DIV, read_only=True) if h.done is None]


def test_refile_creates_no_new_open_item() -> None:
    first = _file("Ready-work check 4 disposition", "a")
    assert _add("Ready-work check 5 disposition", "b") == 0
    assert _add("Ready-work check 6 disposition", "b") == 0
    [only] = _open_briefs()
    assert (only.id, only.created) == (first.id, first.created)
    assert re.fullmatch(r"a\n\nUpdate \d{4}-\d\d-\d\d \d\d:\d\d UTC: b", only.summary)

    h1 = _queue(_handoff("Fix lint", "ruff fails"), 10)
    h2 = _queue(_handoff("Fix lint", "ruff fails"), 20)
    assert h2.id == h1.id
    assert [h.id for h in _open_handoffs()] == [h1.id]


def test_runs_severities_gates_and_opt_out_stay_apart() -> None:
    for extra in (
        ("Tests pass", "ok", "--run", "d-1"),
        ("Tests pass", "ok", "--run", "d-2"),
        ("Tests pass", "ok", "--run", "d-1", "--severity", "blocker"),
        ("gate: pass d-1", "commit: abc1234", "--run", "d-1"),
        ("gate: pass d-1", "commit: def5678", "--run", "d-1"),
        ("Tests pass", "ok", "--run", "d-2"),
    ):
        assert _add(*extra) == 0
    assert len(_open_briefs()) == 5
    assert _add("Tests pass", "ok", "--run", "d-2", "--no-dedupe") == 0
    assert len(_open_briefs()) == 6


def test_brief_replay_after_body_update() -> None:
    first = _file("Fix lint", "ruff fails in 3 files")
    assert _add("Fix lint", "ruff fails in 4 files") == 0
    [updated] = _open_briefs()
    assert updated.id == first.id
    assert updated.summary.endswith(": ruff fails in 4 files")

    assert _add("Fix lint", "ruff fails in 4 files") == 0
    [replayed] = _open_briefs()
    assert replayed == updated


def test_undelivered_handoff_replay_after_body_update() -> None:
    first = _queue(_handoff("Fix lint", "ruff fails in 3 files"), 10)
    update = _handoff("Fix lint", "ruff fails in 4 files")
    updated = _queue(update, 20)
    assert updated.id == first.id
    assert updated.message.endswith(": ruff fails in 4 files")

    assert _queue(update, 30) == updated
    assert _open_handoffs() == [updated]


_LOOKALIKE = "\n\nUpdate 2026-12-20 23:20 UTC: copied log"


def test_brief_text_that_looks_like_an_update_is_not_a_boundary() -> None:
    first = _file("Fix lint", "ruff fails in 3 files" + _LOOKALIKE)
    assert _add("Fix lint", "ruff fails in 4 files" + _LOOKALIKE) == 0
    assert _add("Fix lint", "ruff fails in 4 files" + _LOOKALIKE) == 0
    [only] = _open_briefs()
    assert only.id == first.id
    assert only.entries == (
        "ruff fails in 3 files" + _LOOKALIKE,
        "ruff fails in 4 files" + _LOOKALIKE,
    )


def test_handoff_text_that_looks_like_an_update_is_not_a_boundary() -> None:
    first = _queue(_handoff("Fix lint", "ruff fails in 3 files" + _LOOKALIKE), 10)
    update = _handoff("Fix lint", "ruff fails in 4 files" + _LOOKALIKE)
    updated = _queue(update, 20)
    assert updated.id == first.id
    assert _queue(update, 30) == updated
    assert _open_handoffs() == [updated]
    assert updated.entries == (
        "ruff fails in 3 files" + _LOOKALIKE,
        "ruff fails in 4 files" + _LOOKALIKE,
    )


def test_resolved_brief_or_delivered_handoff_with_news_files_anew() -> None:
    old = _file("Ready-work check 1", "x")
    _ = briefs.resolve_brief(old.id)
    new = _file("Ready-work check 2", "y")
    assert new.id != old.id

    h1 = _queue(_handoff("Fix lint", "ruff fails"), 10)
    _ = handoffs.update_handoff(h1.id, lambda h: replace(h, delivered=11))
    assert _queue(_handoff("Fix lint", "ruff fails"), 12).id == h1.id
    assert _queue(_handoff("Fix lint", "ruff fails in 3 files"), 13).id != h1.id


def test_undelivered_handoff_gains_update_and_priority() -> None:
    title = "Class-Level Architecture Finding"
    msg = "Class-Level Architecture Finding [x] '/r' 'path:a.py' | commits {}"
    h1 = _queue(_handoff(title, msg.format("1111111")), 10)
    urgent = replace(_handoff(title, msg.format("2222222")), priority="urgent")
    h2 = _queue(urgent, 20)
    assert (h2.id, h2.priority) == (h1.id, "urgent")
    assert h2.message.startswith(h1.message)
    assert "2222222" in h2.message
    assert [h.message for h in _open_handoffs()] == [h2.message]


def test_receipt_and_missing_refile_keep_old_behaviour() -> None:
    plain = _handoff("Fix lint", "ruff fails")
    a = handoffs.add_handoff(plain, now=10)
    b = handoffs.add_handoff(plain, now=11)
    c = handoffs.add_handoff(plain, now=12, receipt="r-1", refile=refile_handoff)
    assert len({a.id, b.id, c.id}) == 3


def test_decisions_and_blockers_are_never_merged() -> None:
    for severity in ("decision", "blocker"):
        assert (
            _add("Review commit 1111111", "check 1111111", "--severity", severity) == 0
        )
        assert (
            _add("Review commit 2222222", "check 2222222", "--severity", severity) == 0
        )
    assert len(_open_briefs()) == 4


def test_exact_entry_check_and_standing_handoff_skip() -> None:
    first = _file("Ready-work check 1", "ruff fails in 3 files")
    assert _add("Ready-work check 2", "ruff fails") == 0
    [only] = _open_briefs()
    assert only.id == first.id
    assert "Update " in only.summary
    assert only.summary.endswith(": ruff fails")

    h1 = _queue(_handoff("Fix lint", "ruff fails in 3 files"), 10)
    _ = handoffs.update_handoff(h1.id, lambda h: replace(h, delivered=11))
    assert _queue(_handoff("Fix lint", "ruff fails"), 12).id != h1.id

    s1 = _queue(replace(_handoff("Standing check", "watch"), run_length="8h"), 20)
    s2 = _queue(_handoff("Standing check", "watch"), 21)
    assert s2.id != s1.id


def test_handoff_cli_no_dedupe() -> None:
    base = ["handoff", "add", DIV, "Fix lint", "ruff fails", "--repo", "/r"]
    assert cli.main(base) == 0
    assert cli.main(base) == 0
    assert len(_open_handoffs()) == 1
    assert cli.main([*base, "--no-dedupe"]) == 0
    assert len(_open_handoffs()) == 2


def test_standing_class_finding_files_separately_from_open_finding() -> None:
    title = "Class-Level Architecture Finding"
    message = f"{title} [x] '/r' 'path:a.py' | commits 1111111"
    original = _queue(_handoff(title, message), 10)
    assert (
        cli.main(["handoff", "add", DIV, title, message, "--repo", "/r", "--run", "8h"])
        == 0
    )
    pending = {item.run_length: item for item in _open_handoffs()}
    assert set(pending) == {"", "8h"}
    assert pending[""] == original
    assert pending["8h"].id != original.id
    assert handoff_key(pending["8h"]) != handoff_key(original)


def test_rollout_is_never_a_refile_or_consolidation_target() -> None:
    plain = _handoff("Update CLI", "Install build")
    live = _queue(replace(plain, live_hosts=("tower",), live_checks=("timer",)), 10)
    assert handoff_key(live) is None
    source = _queue(plain, 20)
    assert source.id != live.id
    assert _queue(replace(plain, live_hosts=("tower",)), 30).id != source.id
    assert len(_open_handoffs()) == 3
