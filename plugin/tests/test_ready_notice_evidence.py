"""Exercise notice delivery, historical evidence and circular dependencies offline."""

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from agent_ops import briefs, desk_ready, divisions, ready_work_sources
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
