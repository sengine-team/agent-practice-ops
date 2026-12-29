"""Exercise notice delivery, historical evidence and circular dependencies offline."""

import json
from dataclasses import replace
from pathlib import Path
from threading import Thread
from unittest.mock import Mock

import pytest
from agent_ops import (
    briefs,
    desk_ready,
    desk_ready_snapshot,
    divisions,
    garden_prune,
    ready_work_sources,
)
from agent_ops import guards_evidence as ev
from agent_ops import guards_ready_ack as ack
from agent_ops import ready_work_evidence as ready
from agent_ops.commands import make_runner
from test_guards import DIV, _dispatch, _ev, _hold, _notice
from test_ready_work_independent import H_FREE, H_TAKEN, NOW, _setup


def test_partial_and_wrong_desk_checks_cannot_suppress_the_next_wake():
    ids = tuple(f"handoff h-{i}" for i in range(7))
    body = desk_ready._format_wake_body(DIV, "abc123def456", ids)
    partial = body.partition("\nReady item IDs: ")[0]
    foreign = body.replace(DIV, "other")
    checks = [(2, "short", partial), (3, "foreign", foreign), (4, "broken", body[:-1])]
    assert desk_ready._announcements(DIV, checks, set()) == (set(), {}, "")
    checks.append((1, "ok", body))
    assert desk_ready._announcements(DIV, checks, set()) == (
        set(),
        dict.fromkeys(ids, 1),
        "ok",
    )
    assert not desk_ready.checked_items(partial, DIV)
    assert not desk_ready.checked_items(body.replace("; +2 more", "; +3 more"), DIV)
    assert not desk_ready.checked_items(
        body.replace("Ready item IDs: ", "Ready item IDs:"), DIV
    )


def test_dispatch_metadata_does_not_count_as_a_task(tmp_path):
    records = tmp_path / "dispatches"
    records.mkdir()
    (records / "d-test.json").write_text(
        json.dumps({"dispatch_id": "d-test", "task": "fix h-a", "repo": "h-b"}),
        encoding="utf-8",
    )
    assert ev.task_text(tmp_path, "d-test") == "fix h-a"
    assert ev.task_text(tmp_path, "../dispatches/d-test") == ""


def test_dispatch_and_file_probes_shared_only_within_one_batch(tmp_path, monkeypatch):
    _dispatch(tmp_path, "d-test", "fix h-a and h-b", edit="a.py")
    hold = _hold("d-test", "a.py", "h-c h-d")
    task = Mock(wraps=ev.task_text)
    git = Mock(wraps=make_runner("git"))
    monkeypatch.setattr(ev, "task_text", task)
    batch = {}
    cited = _ev(("d-test",), (hold.id,))
    for key in ("h-a", "h-b", "h-c", "h-d"):
        assert (
            ack.ready_ack_refusal(
                _notice([f"handoff {key}"]), cited, git=git, batch=batch
            )
            == ""
        )
    task.assert_called_once()
    assert git.call_count == 2
    assert ack.ready_ack_refusal(_notice(["handoff h-c"]), cited, git=git) == ""
    assert git.call_count == 4


def test_git_names_are_not_split_on_arrows(tmp_path):
    row = _dispatch(tmp_path, "d-test", "fix h-a", edit="a -> b")
    assert ev.changed_files(
        Path(row.worktree), row.base_commit, make_runner("git")
    ) == {"a -> b"}


@pytest.mark.parametrize("data", ["{", "[false]", '{"id": "h-a"}'])
def test_corrupt_live_handoffs_block_ready_ack(tmp_path, monkeypatch, data):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    folder = tmp_path / "agent-ops" / "handoffs"
    folder.mkdir(parents=True)
    (folder / f"{DIV}.json").write_text(data, encoding="utf-8")
    reason = ack.ready_ack_refusal(_notice(["handoff h-a"]), _ev())
    assert "evidence could not be read" in reason


def test_archive_stream_preserves_duplicate_and_malformed_evidence(
    tmp_path, monkeypatch
):
    folder = tmp_path / "archive" / "handoffs"
    folder.mkdir(parents=True)
    file = folder / f"{DIV}.jsonl"
    item = replace(_notice(["handoff h-a"]), inbox=False, done=3)
    line = json.dumps(item.to_dict()) + "\n"
    file.write_text(line, encoding="utf-8")

    original = Path.read_text

    def reject(path, **kwargs):
        if path == file:
            raise AssertionError("whole archive read")
        return original(path, **kwargs)

    monkeypatch.setattr(Path, "read_text", reject)
    assert ev.done_handoffs(DIV, tmp_path) == {item.id}
    file.write_text(line * 2, encoding="utf-8")
    assert not ev.done_handoffs(DIV, tmp_path)
    file.write_text(line + "invalid", encoding="utf-8")
    with pytest.raises(ev.EvidenceError, match="Invalid handoffs archive"):
        ev.done_handoffs(DIV, tmp_path)


def test_circular_waits_resurface_but_downstream_work_stays_blocked(
    tmp_path, monkeypatch
):
    _, root, configured = _setup(tmp_path)
    division = next(iter(configured))

    def unexpected(*_args):
        raise AssertionError("no worker or capacity references")

    monkeypatch.setattr(ready_work_sources, "capacity_evidence", unexpected)
    monkeypatch.setattr(ready_work_sources, "isolated_dispatches", unexpected)
    summary = f"defer dependency {H_TAKEN} handoff {H_FREE}\ndefer dependency {H_FREE} handoff {H_TAKEN}\ndefer dependency {H_FREE} handoff downstream"
    briefs.add_brief(
        briefs.BriefInput(division, "waiting", summary, "decision"),
        now=NOW,
        state_dir=root,
    )
    evidence = ready.deferrals(division, root)
    assert evidence.waiting == {"handoff downstream"}
    assert evidence.reconsider == {f"handoff {H_FREE}": NOW, f"handoff {H_TAKEN}": NOW}


def test_incomplete_queue_row_cannot_hide_work(tmp_path):
    root = tmp_path / "state"
    divisions.atomic_write(
        root / "dispatch-queue.json",
        json.dumps({"queue": [{"id": "q", "division": DIV}]}),
    )
    briefs.add_brief(
        briefs.BriefInput(DIV, "waiting", "defer capacity q handoff h-a", "decision"),
        now=NOW,
        state_dir=root,
    )
    assert ready.deferrals(DIV, root).reconsider == {"handoff h-a": NOW}


def test_active_deferral_strips_resolved_reconsider_on_unchanged_open_authority(
    tmp_path,
):
    root = tmp_path / "state"
    decision = briefs.add_brief(
        briefs.BriefInput(DIV, "Owner decision", "choose scope", "decision"),
        now=NOW - 100,
        state_dir=root,
    )
    blocker = briefs.add_brief(
        briefs.BriefInput(DIV, "Open blocker", "still open", "blocker"),
        now=NOW - 100,
        state_dir=root,
    )
    old_auth = briefs.add_brief(
        briefs.BriefInput(
            DIV, "defer1", f"defer authority {decision.id} handoff h-a", "decision"
        ),
        now=NOW - 50,
        state_dir=root,
    )
    old_dep = briefs.add_brief(
        briefs.BriefInput(
            DIV, "defer2", f"defer dependency {blocker.id} handoff h-b", "decision"
        ),
        now=NOW - 50,
        state_dir=root,
    )
    assert briefs.resolve_brief(old_auth.id, now=NOW + 10, state_dir=root)
    assert briefs.resolve_brief(old_dep.id, now=NOW + 10, state_dir=root)
    briefs.add_brief(
        briefs.BriefInput(
            DIV, "defer1-new", f"defer authority {decision.id} handoff h-a", "decision"
        ),
        now=NOW + 15,
        state_dir=root,
    )
    briefs.add_brief(
        briefs.BriefInput(
            DIV, "defer2-new", f"defer dependency {blocker.id} handoff h-b", "decision"
        ),
        now=NOW + 15,
        state_dir=root,
    )

    evidence = ready.deferrals(DIV, root)
    assert evidence.waiting == {"handoff h-a", "handoff h-b"}
    assert "handoff h-a" not in evidence.reconsider
    assert "handoff h-b" not in evidence.reconsider


def test_stale_deferrals_use_retirement_timestamps_for_reconsider() -> None:
    from agent_ops import briefs, divisions, handoffs, ready_work_evidence

    root = divisions.state_path()
    blocker = briefs.add_brief(
        briefs.BriefInput("agent-practice", "Blocker", "blocked", "blocker"),
        now=100.0,
        state_dir=root,
    )
    prereq = handoffs.add_handoff(
        handoffs.HandoffInput("agent-practice", "Prereq", "body"),
        now=100.0,
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "Defer",
            (
                f"defer dependency {blocker.id} handoff h-blocked\n"
                f"defer dependency {prereq.id} handoff h-prereq\n"
                "defer capacity q-vanished handoff h-cap\n"
                "defer worker d-vanished handoff h-worker"
            ),
            "decision",
        ),
        now=110.0,
        state_dir=root,
    )
    assert briefs.resolve_brief(blocker.id, state_dir=root, now=500.0) is not None
    assert handoffs.mark_done(prereq.id, now=600.0) is not None

    evidence = ready_work_evidence.deferrals("agent-practice", root, moment=900.0)
    assert evidence.waiting == frozenset()
    assert evidence.reconsider["handoff h-blocked"] == 500.0
    assert evidence.reconsider["handoff h-prereq"] == 600.0
    assert evidence.reconsider["handoff h-cap"] == 900.0
    assert evidence.reconsider["handoff h-worker"] == 900.0


ITEM_I, ITEM_J = "handoff h-i", "handoff h-j"
RECEIPT_KEY = f"ready-work:{DIV}:abc123def456"


def _file(root, summary, now, title="Ready-work check t", severity="decision"):
    item = briefs.BriefInput(DIV, title, summary, severity, notify=False)
    return briefs.add_brief(item, now=now, state_dir=root)


def _blocker(root, name):
    return _file(root, "open", NOW - 100, title=name, severity="blocker")


def _defer(blocker, *items):
    return "\n".join(f"defer dependency {blocker.id} {item}" for item in items)


def _keyed(root, fingerprint, lines, now):
    return _file(root, f"ready-work:{DIV}:{fingerprint}\n{lines}", now)


def _row(root, brief):
    rows = briefs.list_briefs(DIV, state_dir=root, include_resolved=True)
    return next((b for b in rows if b.id == brief.id), None)


def test_newer_receipt_replaces_older_deferral_for_the_same_item(tmp_path):
    root = tmp_path / "state"
    b1, b2 = _blocker(root, "one"), _blocker(root, "two")
    _keyed(root, "a" * 12, _defer(b1, ITEM_I), NOW)
    newer = _keyed(root, "b" * 12, _defer(b2, ITEM_I), NOW + 1)
    assert briefs.resolve_brief(b2.id, now=NOW + 2, state_dir=root)

    for moment in (NOW + 3, NOW + 4):
        evidence = ready.deferrals(DIV, root, moment=moment)
        assert ITEM_I not in evidence.waiting
        assert _row(root, newer).resolved is not None


def test_item_only_in_older_receipt_still_waits(tmp_path):
    root = tmp_path / "state"
    b1 = _blocker(root, "one")
    _keyed(root, "a" * 12, _defer(b1, ITEM_I), NOW)
    _keyed(root, "b" * 12, _defer(b1, ITEM_J), NOW + 1)
    assert ready.deferrals(DIV, root).waiting == {ITEM_I, ITEM_J}


def test_keyed_receipt_auto_closes_when_all_defers_end(tmp_path):
    root = tmp_path / "state"
    done = _keyed(root, "a" * 12, "defer capacity q-gone handoff h-c", NOW)
    prose = _keyed(root, "b" * 12, "why\ndefer capacity q-gone handoff h-d", NOW)
    blocker = _blocker(root, "one")
    old = _keyed(root, "c" * 12, _defer(blocker, ITEM_I), NOW)
    _keyed(root, "d" * 12, _defer(blocker, ITEM_I), NOW + 5)

    evidence = ready.deferrals(DIV, root, moment=NOW + 9)

    assert _row(root, done).resolved == NOW + 9
    assert _row(root, prose).resolved is None
    assert _row(root, old).resolved == NOW + 5
    assert evidence.waiting == {ITEM_I}
    assert ITEM_I not in evidence.reconsider
    assert ITEM_I not in evidence.resolved


def _replaced_then_archived(root):
    """X defers i and j, Y defers i, then Y is resolved and archived."""
    blocker = _blocker(root, "one")
    older = _keyed(root, "a" * 12, _defer(blocker, ITEM_I, ITEM_J), NOW)
    newer = _keyed(root, "b" * 12, _defer(blocker, ITEM_I), NOW + 1)
    assert briefs.resolve_brief(newer.id, now=NOW + 2, state_dir=root)
    assert garden_prune.run_upkeep(root, now=NOW + 3).briefs_archived == 1
    assert _row(root, newer) is None
    return older, root / "archive" / "briefs" / f"{DIV}.jsonl"


def test_archived_receipt_keeps_older_line_replaced(tmp_path):
    root = tmp_path / "state"
    older, _ = _replaced_then_archived(root)
    evidence = ready.deferrals(DIV, root, moment=NOW + 4)
    assert evidence.waiting == {ITEM_J}
    assert _row(root, older).resolved is None


def test_archived_receipt_never_defers_by_itself(tmp_path):
    root = tmp_path / "state"
    _, archive = _replaced_then_archived(root)
    row = json.loads(archive.read_text(encoding="utf-8"))
    row["resolved"] = None
    row["summary"] += "\ndefer dependency b-x handoff h-only-archived"
    archive.write_text(json.dumps(row) + "\n", encoding="utf-8")
    evidence = ready.deferrals(DIV, root)
    assert evidence.waiting == {ITEM_J}
    assert "handoff h-only-archived" not in evidence.reconsider


@pytest.mark.parametrize("damage", [b"{", b"[]\n", b"\xff\n", None])
def test_unreadable_archive_keeps_holds_and_closes_nothing(tmp_path, damage):
    root = tmp_path / "state"
    older, archive = _replaced_then_archived(root)
    if damage is None:
        archive.unlink()
        archive.mkdir()
    else:
        archive.write_bytes(archive.read_bytes() + damage)

    evidence = ready.deferrals(DIV, root, moment=NOW + 4)

    # The replaced wait on I comes back until the archive is repaired.
    assert evidence.waiting == {ITEM_I, ITEM_J}
    assert evidence.reconsider == {}
    assert _row(root, older).resolved is None


def _damaged_archive(root):
    path = root / "archive" / "briefs" / f"{DIV}.jsonl"
    divisions.atomic_write(path, "{\n")


@pytest.mark.parametrize("newer_resolved", [False, True])
def test_unreadable_archive_closes_no_replaced_receipt(tmp_path, newer_resolved):
    root = tmp_path / "state"
    blocker = _blocker(root, "one")
    older = _keyed(root, "a" * 12, _defer(blocker, ITEM_I), NOW)
    newer = _keyed(root, "b" * 12, _defer(blocker, ITEM_I), NOW + 1)
    if newer_resolved:
        assert briefs.resolve_brief(newer.id, now=NOW + 2, state_dir=root)
    _damaged_archive(root)
    ready.deferrals(DIV, root, moment=NOW + 4)
    assert _row(root, older).resolved is None


def test_unreadable_archive_closes_only_other_decisions(tmp_path):
    root = tmp_path / "state"
    line = "defer capacity q-gone handoff h-c"
    receipt = _keyed(root, "a" * 12, line, NOW)
    other = _file(root, line.replace("h-c", "h-d"), NOW, title="Owner hold")
    _damaged_archive(root)

    evidence = ready.deferrals(DIV, root, moment=NOW + 9)

    assert _row(root, receipt).resolved is None
    assert _row(root, other).resolved == NOW + 9
    assert evidence.reconsider == {"handoff h-c": NOW, "handoff h-d": NOW + 9}


def test_unreadable_archive_leaves_dependency_edges_alone(tmp_path):
    _, root, configured = _setup(tmp_path)
    division = next(iter(configured))
    briefs.add_brief(
        briefs.BriefInput(
            division,
            "Ready-work check edges",
            f"defer dependency {H_FREE} handoff downstream",
            "decision",
        ),
        now=NOW,
        state_dir=root,
    )
    readable = ready.deferrals(division, root)
    divisions.atomic_write(root / "archive" / "briefs" / f"{division}.jsonl", "{\n")
    assert ready.deferrals(division, root) == readable
    assert readable.waiting == {"handoff downstream"}


def test_archive_read_waits_for_an_append_in_progress(tmp_path):
    root = tmp_path / "state"
    _, archive = _replaced_then_archived(root)
    record = archive.read_text(encoding="utf-8")
    found = []
    reader = Thread(target=lambda: found.append(briefs.archived_briefs(DIV, root)))
    with divisions.file_lock(archive), archive.open("a", encoding="utf-8") as handle:
        _ = handle.write(record[:20])
        handle.flush()
        reader.start()
        reader.join(0.3)
        assert reader.is_alive()
        _ = handle.write(record[20:])
    reader.join(5)
    assert [len(rows) for rows in found if rows is not None] == [2]


@pytest.mark.parametrize(
    ("fingerprint", "valid"),
    [
        ("0123456789ab", True),
        ("0123456789a", False),
        ("0123456789abc", False),
        ("0123456789AB", False),
        ("0123456789ag", False),
    ],
)
def test_ready_work_key_needs_twelve_lowercase_hex(fingerprint, valid):
    key = f"ready-work:{DIV}:{fingerprint}"
    brief = briefs.Brief("b-1", DIV, "Ready-work check t", key, "decision", NOW)
    assert brief.ready_work_key == (key if valid else None)


def test_newer_receipt_does_not_replace_another_decisions_hold(tmp_path):
    root = tmp_path / "state"
    held, done = _blocker(root, "held"), _blocker(root, "done")
    _file(root, _defer(held, ITEM_I), NOW, title="Owner hold")
    _keyed(root, "a" * 12, _defer(done, ITEM_I), NOW + 1)
    assert briefs.resolve_brief(done.id, now=NOW + 2, state_dir=root)
    assert ready.deferrals(DIV, root).waiting == {ITEM_I}


def test_another_divisions_archived_receipt_replaces_nothing(tmp_path):
    root = tmp_path / "state"
    _, archive = _replaced_then_archived(root)
    row = json.loads(archive.read_text(encoding="utf-8"))
    row["division"] = "other"
    archive.write_text(json.dumps(row) + "\n", encoding="utf-8")
    assert ready.deferrals(DIV, root).waiting == {ITEM_I, ITEM_J}


def test_replaced_lines_add_no_epoch_when_a_receipt_closes(tmp_path):
    root = tmp_path / "state"
    blocker = _blocker(root, "one")
    older = _keyed(root, "a" * 12, _defer(blocker, ITEM_I), NOW)
    newer = _keyed(root, "b" * 12, _defer(blocker, ITEM_I), NOW + 1)
    assert briefs.resolve_brief(newer.id, now=NOW + 2, state_dir=root)
    assert garden_prune.run_upkeep(root, now=NOW + 3).briefs_archived == 1

    evidence = ready.deferrals(DIV, root, moment=NOW + 4)

    assert _row(root, older).resolved == NOW + 1
    assert evidence.reconsider == {}
    assert evidence.resolved == {}


def test_archive_is_not_read_without_a_replaceable_line(tmp_path, monkeypatch):
    root = tmp_path / "state"
    _file(root, _defer(_blocker(root, "one"), ITEM_I), NOW, title="Owner hold")
    monkeypatch.setattr(briefs, "archived_briefs", Mock(side_effect=AssertionError))
    assert ready.deferrals(DIV, root).waiting == {ITEM_I}


def test_wake_body_keeps_one_exact_key():
    fingerprint = RECEIPT_KEY.rsplit(":", 1)[1]
    body = desk_ready._format_wake_body(DIV, fingerprint, (ITEM_I,))
    assert desk_ready_snapshot.exact_snapshot(body, DIV) == (
        RECEIPT_KEY,
        frozenset({ITEM_I}),
    )
    assert f"`Ready-work check {fingerprint} ...`" in body
    assert "put the key alone on its first line" in body
