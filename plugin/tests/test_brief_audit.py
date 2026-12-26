"""Exercise history changes against real local Git ancestry and scratch ledgers."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    brief_audit,
    brief_audit_git,
    brief_list_view,
    briefs,
    cli,
    dashboard_snapshot_rows,
    dispatch_worktree_store,
    division_ready,
    division_status_store,
)
from agent_ops import brief_audit_store as store
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from pathlib import Path

_PASS = "b-20261221-1445-a0a0"
_FAIL = "b-20261221-1442-a0a1"
_HANDOFF = "h-20261221-1442-a0a2"
_RUN = "d-20261221-1443-a0a3"


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    for key in (
        "AGENT_OPS_MODE",
        "AGENT_OPS_DIVISION",
        "AGENT_OPS_DISPATCH_ID",
        "AGENT_RUNS_MODE",
        "AGENT_RUNS_UNIT",
    ):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / "agent-ops"
    repo = tmp_path / "project"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgSign=false",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            text=True,
        ).strip()

    _ = git("init", "-q", "-b", "master")
    _ = git("commit", "--allow-empty", "-qm", "base")
    commit = git("rev-parse", "HEAD")
    _ = git("switch", "-qc", "worker")
    _ = git("commit", "--allow-empty", "-qm", "not landed")
    off = git("rev-parse", "HEAD")
    path = store.source(root, "tools")
    path.parent.mkdir(parents=True)
    row = JsonObject(
        id=_PASS,
        division="tools",
        severity="info",
        title="gate: pass",
        summary=f"commit: {commit}",
        run_id=_RUN,
        repo=str(repo),
        created=10,
        custom="retained",
    )
    _ = path.write_text(
        json.dumps(
            [
                row,
                JsonObject(row, id="off", summary=f"commit: {off}"),
                JsonObject(
                    row,
                    id="review",
                    summary=f"commit: {commit}\nNext is a live install",
                ),
                JsonObject(
                    row,
                    id=_FAIL,
                    severity="blocker",
                    title="gate: fail",
                    created=1,
                    run_id="earlier",
                ),
                JsonObject(row, id="action", title="review landing", work="action"),
                JsonObject(row, id="linked", handoff_id=_HANDOFF),
            ]
        )
    )
    (root / "handoffs").mkdir()
    _ = (root / "handoffs/tools.json").write_text(
        json.dumps(
            [
                JsonObject(
                    id=_HANDOFF, created=1, done=None, runs=[_RUN], division="tools"
                )
            ]
        )
    )
    _ = (root / "dispatch-worktrees.json").write_text(
        json.dumps(
            [
                JsonObject(
                    division="tools",
                    dispatch_id=_RUN,
                    repo=str(repo),
                    goal=f"fix {_FAIL}",
                    status="merged",
                )
            ]
        )
    )
    return root


def test_reversible_history(ledger: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = store.source(ledger, "tools")
    raw = path.read_bytes()
    command = ["brief", "audit", "--division", "tools"]
    assert cli.main(command) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["eligible"] == [_PASS]
    assert preview["receipts"]["off"]["ancestry"] == "off master"
    assert _PASS in preview["groups"][_RUN]
    assert preview["failed_gates"][0]["later_receipts"] == [_PASS, "review"]
    assert preview["handoffs"][0]["later_receipts"] == [_PASS, "review"]
    assert path.read_bytes() == raw
    assert cli.main([*command, "--apply", preview["apply"]]) == 0
    receipt = json.loads(capsys.readouterr().out)["undo"]
    assert store.read(path)[_PASS]["work"] == "history"
    assert cli.main([*command, "--undo", receipt]) == 0
    assert json.loads(path.read_text()) == json.loads(raw)


def test_hold_and_changed_evidence(ledger: Path) -> None:
    preview = brief_audit.report(ledger, "tools")
    path = ledger / "merge-holds.json"
    _ = path.write_text(json.dumps([JsonObject(key=_RUN, released=None)]))
    with pytest.raises(ValueError, match="changed"):
        _ = store.apply(ledger, "tools", str(preview["apply"]))
    _ = path.write_text("invalid")
    assert brief_audit.report(ledger, "tools")["eligible"] == []
    with pytest.raises(ValueError, match="division"):
        _ = store.source(ledger, "../escape")


def test_audit_refuses_nonregular_ledgers_and_scoped_digest_bypass(
    ledger: Path,
) -> None:
    path = store.source(ledger, "tools")
    preview = brief_audit.report(ledger, "tools")
    original = path.read_bytes()
    with pytest.raises(ValueError, match="changed"):
        _ = store.apply(ledger, "tools", "wrong", frozenset({_RUN}))
    assert path.read_bytes() == original
    invalid = store.source(ledger, "invalid")
    invalid.mkdir()
    with pytest.raises(ValueError, match="invalid brief ledger"):
        _ = store.read(invalid)
    assert preview["eligible"] == [_PASS]


def test_audit_receipt_requires_unchanged_edit_digest(ledger: Path) -> None:
    preview = brief_audit.report(ledger, "tools")
    token = store.apply(ledger, "tools", str(preview["apply"]))
    receipt = ledger / "brief-audits" / "tools" / f"{token}.json"
    record = loads_object(receipt.read_text(encoding="utf-8"))
    assert record is not None
    record["edits_digest"] = "tampered"
    receipt.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid receipt"):
        _ = store.undo(ledger, "tools", token)


def test_audit_undo_accepts_legacy_receipt_shape(ledger: Path) -> None:
    preview = brief_audit.report(ledger, "tools")
    token = store.apply(ledger, "tools", str(preview["apply"]))
    receipt = ledger / "brief-audits" / "tools" / f"{token}.json"
    record = loads_object(receipt.read_text(encoding="utf-8"))
    assert record is not None
    legacy = JsonObject(
        edits=record["edits"], division=record["division"], token=record["token"]
    )
    receipt.write_text(json.dumps(legacy), encoding="utf-8")
    assert store.undo(ledger, "tools", token) == 1


def test_classify_after_merge(ledger: Path) -> None:
    registry = ledger / "dispatch-worktrees.json"
    _ = registry.write_text(registry.read_text().replace("merged", "active"))
    dispatch_worktree_store.finish_records(_RUN, "merged", ledger)
    path = store.source(ledger, "tools")
    rows = store.read(path)
    assert rows[_PASS]["work"] == "history"
    receipt = briefs.brief_from_json(rows[_PASS])
    assert receipt is not None
    assert (
        briefs.WorkEvidence(frozenset({_RUN}), frozenset()).classify(receipt)
        == "review"
    )
    assert "work" not in rows["off"]
    assert rows["review"]["work"] == "history"
    token = next((ledger / "brief-audits/tools").glob("*.json")).stem
    rows[_PASS]["summary"] = "new evidence"
    _ = path.write_text(json.dumps(list(rows.values())))
    with pytest.raises(ValueError, match="undo refused"):
        _ = store.undo(ledger, "tools", token)


def test_after_merge_marks_non_hold_info_briefs(ledger: Path) -> None:
    path = store.source(ledger, "tools")
    rows = store.read(path)
    base = dict(rows[_PASS])
    plain = JsonObject(
        base, id="plain-info", title="Completed cleanup", summary="All done."
    )
    held = JsonObject(
        base,
        id="held-info",
        title="Completed cleanup",
        summary="Done. hold: waiting for owner",
    )
    _ = path.write_text(json.dumps([*rows.values(), plain, held]))
    registry = ledger / "dispatch-worktrees.json"
    _ = registry.write_text(registry.read_text().replace("merged", "active"))
    dispatch_worktree_store.finish_records(_RUN, "merged", ledger)
    updated = store.read(path)
    assert updated["plain-info"]["work"] == "history"
    assert "work" not in updated["held-info"]


def test_open_actions_across_views(
    ledger: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        cli.main(["brief", "list", "--division", "tools", "--status", "open", "--json"])
        == 0
    )
    output = loads_object(capsys.readouterr().out)
    assert output is not None
    counts = briefs.work_counter({}, ledger)("tools")
    assert output["total"] == counts["open_briefs"] == 2
    assert counts["open_work"] == 3
    projection = dashboard_snapshot_rows.project_rows(
        "divisions", [{"id": "tools", "label": "tools", **counts}]
    )
    assert projection[0]["open_work"] == 3
    assert projection[0]["open_briefs"] == output["total"]
    evidence = briefs.work_evidence(ledger)
    garden = brief_list_view.actionable_briefs(
        [
            b
            for b in briefs.list_briefs("tools", state_dir=ledger)
            if evidence.classify(b) == "open"
        ]
    )
    assert {b.id for b in garden.items} == {_FAIL, "action"}
    titles, pending = division_status_store.snapshot_lists(ledger, "tools")
    assert sorted(titles) == ["gate: fail", "review landing"]
    assert len(pending) == 1
    ready = division_ready._ready_briefs(
        "tools", division_ready.ReadyScope(ledger, 500), frozenset({_RUN})
    )
    assert "brief action: review landing" in ready


def test_deepening_invalidates_cached_ancestry_at_same_tip(ledger: Path) -> None:
    repo = ledger.parent / "project"

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True
        ).strip()

    base = git("rev-parse", "master")
    tip = git("rev-parse", "worker")
    _ = git("update-ref", "refs/heads/master", tip)
    shallow = repo / ".git/shallow"
    _ = shallow.write_text(tip + "\n", encoding="utf-8")
    proofs = {"base": JsonObject(repo=str(repo), commit=base)}
    cache = JsonObject()
    brief_audit_git.verify(proofs, cache)
    assert proofs["base"]["ancestry"] == "off master"
    shallow.unlink()
    brief_audit_git.verify(proofs, cache)
    assert proofs["base"]["ancestry"] == "on master"


@pytest.mark.parametrize("status", ["pending", "queued", "delivered"])
def test_legacy_handoff_counts_match_status(ledger: Path, status: str) -> None:
    row = JsonObject(id=_HANDOFF, division="tools", status=status)
    path = ledger / "handoffs/tools.json"
    _ = path.write_text(json.dumps([row, JsonObject(row, id="old", done=1)]))
    assert len(division_status_store.snapshot_lists(ledger, "tools")[1]) == 1
    assert briefs.work_counter({}, ledger)("tools")["open_work"] == 3
    assert brief_audit.report(ledger, "tools")["open_work"] == 3


def test_only_unique_canonical_handoffs_count_as_work(ledger: Path) -> None:
    path = ledger / "handoffs/tools.json"
    original = JsonObject(id=_HANDOFF, division="tools", done=None, created=1)
    _ = path.write_text(
        json.dumps(
            [
                original,
                original,
                JsonObject(original, id="mirror", inbox=True),
                JsonObject(original, id="old", merged_into=_HANDOFF),
            ]
        )
    )
    assert briefs.work_counter({}, ledger)("tools")["open_work"] == 3
    assert brief_audit.report(ledger, "tools")["open_work"] == 3
    assert len(division_status_store.snapshot_lists(ledger, "tools")[1]) == 1
    _ = path.write_text(json.dumps([JsonObject(original, merged_into="replacement")]))
    linked = next(
        b for b in briefs.list_briefs("tools", state_dir=ledger) if b.handoff_id
    )
    assert briefs.work_evidence(ledger).classify(linked) == "review"


@pytest.mark.parametrize(
    "fields",
    [
        {"inbox": "false"},
        {"inbox": 1},
        {"merged_into": True},
        {"merged_into": ["target"]},
        {"merged_into": "   "},
    ],
)
def test_malformed_flags_keep_unfinished_handoff_visible(
    ledger: Path, fields: dict[str, object]
) -> None:
    row = dict(fields, id=_HANDOFF, division="tools", done=None, created=1)
    _ = (ledger / "handoffs/tools.json").write_text(json.dumps([row]))
    assert briefs.work_counter({}, ledger)("tools")["open_work"] == 3
    assert brief_audit.report(ledger, "tools")["open_work"] == 3
    assert len(division_status_store.snapshot_lists(ledger, "tools")[1]) == 1


@pytest.mark.parametrize(
    ("filename", "identity"),
    [
        ("decisions.json", "id"),
        ("merge-holds.json", "key"),
        ("handoffs/tools.json", "id"),
    ],
)
def test_bad_evidence_identity_blocks_history_without_hiding_valid_rows(
    ledger: Path, filename: str, identity: str
) -> None:
    path = ledger / filename
    valid = {identity: _HANDOFF, "active": True, "division": "tools", "done": None}
    _ = path.write_text(json.dumps([valid, {identity: "  "}, {identity: 123}, {}]))
    before = path.read_bytes()
    evidence = briefs.work_evidence(ledger)
    assert evidence.incomplete == (path.name,)
    if filename.startswith("handoffs/"):
        assert evidence.handoffs == {("tools", _HANDOFF)}
    else:
        assert evidence.protected == {_HANDOFF}
    assert brief_audit.report(ledger, "tools")["eligible"] == []
    assert path.read_bytes() == before
