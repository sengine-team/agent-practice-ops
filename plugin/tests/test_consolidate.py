"""Replay stored queue records through the read-only consolidation report."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    cli,
    consolidate,
    consolidate_holds,
    consolidate_receipts,
    consolidate_store,
    consolidate_undo,
    divisions,
    divisions_io,
    garden_prune,
    merge_holds,
)
from agent_ops.brief_records import Brief, brief_from_json
from agent_ops.consolidate_keys import brief_key, handoff_key
from agent_ops.handoff_records import Handoff, decode_handoff

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

DIVISION = "agent-practice"
NOW = 100_000.0


def _review(ident: str, target: int, revision: int) -> Handoff:
    title = "Class-Level Architecture Finding"
    return Handoff(
        id=ident,
        division=DIVISION,
        title=title,
        message=f"{title} [{DIVISION}] '/repo' 'path:module-{target}.py' | commits {revision:040x}",
        created=1,
        delivered=2,
    )


def test_report_projects_counts_without_writing(tmp_path: Path) -> None:
    handoffs = [
        _review(f"h-{target:02}-{revision}", target, revision)
        for target in range(30)
        for revision in range(4)
    ]
    handoffs.extend(
        [
            replace(handoffs[0], id="bound", runs=("run",)),
            replace(handoffs[0], id="fresh", created=NOW - 1),
            replace(handoffs[0], id="closed", done=3),
        ]
    )
    path = tmp_path / "handoffs" / "inbox" / f"{DIVISION}.json"
    divisions.write_json_list(path, [handoff.to_dict() for handoff in handoffs])
    before = path.read_bytes()
    groups = consolidate.plan(tmp_path, brief_from_json, now=NOW)
    assert groups == consolidate.plan(
        tmp_path, brief_from_json, now=NOW, allowed=frozenset({DIVISION})
    )
    assert len(groups) == 30
    assert sum(group.before for group in groups) == 122
    assert sum(group.before - len(group.copies) for group in groups) == 32
    assert all(group.survivor.endswith("-0") for group in groups)
    assert all(len(group.copies) == 3 for group in groups)
    assert path.read_bytes() == before
    assert sorted(tmp_path.rglob("*.json")) == [path]
    assert not list(tmp_path.rglob("*.lock"))


def test_gates_and_held_briefs_are_skipped(tmp_path: Path) -> None:
    ready = Brief(
        "ready", DIVISION, "Ready-work check 1 disposition", "first", "info", 1
    )
    records = [
        ready,
        replace(ready, id="second", title="Ready-work check 2 disposition", created=2),
        replace(
            ready,
            id="hold",
            title="Ready-work check 3 disposition",
            summary="hold: review",
        ),
        replace(ready, id="decision", severity="decision"),
        replace(ready, id="blocker", severity="blocker"),
        replace(ready, id="run", run_id="d-test"),
        replace(ready, id="gate-title", title="Worker GATE: PASS with checks"),
        replace(
            ready, id="gate-body", summary="Completed. Gate: pass, commit: " + "a" * 40
        ),
    ]
    assert all(brief_key(brief) is None for brief in records[-2:])
    path = tmp_path / "briefs" / f"{DIVISION}.json"
    divisions.write_json_list(path, [brief.to_dict() for brief in records])
    before = path.read_bytes()
    (group,) = consolidate.plan(tmp_path, brief_from_json, now=NOW)
    assert (group.survivor, group.copies, group.before) == ("ready", ("second",), 6)
    summary = garden_prune.run_upkeep(
        tmp_path, now=NOW, policy=garden_prune.PrunePolicy(dry_run=True)
    )
    assert group.line() in summary.append_markdown("Garden\n")
    assert path.read_bytes() == before


@pytest.mark.parametrize("kind", ["sprawl", "truncated"])
def test_legacy_handoffs_with_incomplete_cause_data_are_skipped(kind: str) -> None:
    item = _review("h-review", 1, 1)
    if kind == "sprawl":
        item = replace(
            item, id="garden-sprawl-repo", title="Refactor Sprawl debt in repo"
        )
    else:
        item = replace(
            item,
            title="Garden escalation (6 L2, 0 L3)",
            message="L2 (6): first; second; third; fourth; fifth (+1 more)\nDigest: /report",
        )
    assert handoff_key(item) is None


def test_cli_reports_only_requested_division(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    state = tmp_path / "agent-ops"
    item = _review("h-one", 1, 1)
    path = state / "handoffs" / f"{DIVISION}.json"
    divisions.write_json_list(
        path, [item.to_dict(), replace(item, id="h-two").to_dict()]
    )
    other = state / "handoffs" / "other.json"
    divisions.write_json_list(
        other,
        [
            replace(item, id=ident, division="other").to_dict()
            for ident in ("h-three", "h-four")
        ],
    )
    before = {file: file.read_bytes() for file in (path, other)}
    assert cli.main(("consolidate", "--division", DIVISION), now=NOW) == 0
    output = capsys.readouterr().out
    assert "class-finding: 1 group(s)" in output
    assert "2 → 1 projected (survivor h-one, copies h-two)" in output
    assert "other" not in output
    assert {file: file.read_bytes() for file in (path, other)} == before
    assert sorted(state.rglob("*.json")) == sorted(before)
    assert not list(state.rglob("*.lock"))


@pytest.mark.parametrize(
    ("title", "message"),
    [
        ("Owner: new request", "Details"),
        ("Owner answer for decision", "Details"),
        ("Follow-up", "This follows an owner directive."),
    ],
)
def test_owner_handoffs_have_no_key(title: str, message: str) -> None:
    item = replace(_review("h-review", 1, 1), title=title, message=message)
    assert handoff_key(item) is None


def test_unreadable_hold_store_only_stops_the_preview(tmp_path: Path) -> None:
    hold_store = tmp_path / "merge-holds.json"
    hold_store.write_text("invalid", encoding="utf-8")
    summary = garden_prune.run_upkeep(
        tmp_path, now=NOW, policy=garden_prune.PrunePolicy(dry_run=True)
    )
    assert "Consolidation preview unavailable" in summary.append_markdown("Garden\n")
    assert hold_store.read_text(encoding="utf-8") == "invalid"


def test_hold_reader_matches_the_merge_hold_store(tmp_path: Path) -> None:
    rows = [
        {
            "id": "m1",
            "key": "d-open",
            "reason": "r",
            "authority": "owner",
            "created": 1,
            "source": "b-open",
        },
        {
            "id": "m2",
            "key": "d-done",
            "reason": "r",
            "authority": "owner",
            "created": 1,
            "released": 2,
        },
    ]
    divisions.write_json_list(tmp_path / consolidate_holds.HOLD_STORE, rows)
    expected = {
        value
        for hold in merge_holds.load_holds(tmp_path)
        if hold.released is None
        for value in (hold.key, hold.source)
    }
    assert consolidate_holds.open_hold_ids(tmp_path) == expected == {"d-open", "b-open"}


_GOOD_HOLD = {
    "id": "m1",
    "key": "d-a",
    "reason": "r",
    "authority": "lead",
    "created": 1,
}


def test_hold_reader_includes_the_default_cli_source(tmp_path: Path) -> None:
    divisions.write_json_list(tmp_path / consolidate_holds.HOLD_STORE, [_GOOD_HOLD])
    assert consolidate_holds.open_hold_ids(tmp_path) == {"d-a", "cli"}
    assert merge_holds.load_holds(tmp_path)[0].source == "cli"


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(["not a hold"], id="non-object-row"),
        pytest.param([{**_GOOD_HOLD, "id": ""}], id="missing-id"),
        pytest.param(
            [{k: v for k, v in _GOOD_HOLD.items() if k != "key"}], id="missing-key"
        ),
        pytest.param(
            [{k: v for k, v in _GOOD_HOLD.items() if k != "reason"}],
            id="missing-reason",
        ),
        pytest.param([{**_GOOD_HOLD, "authority": "anyone"}], id="bad-authority"),
        pytest.param([{**_GOOD_HOLD, "created": "soon"}], id="bad-created"),
        pytest.param([{**_GOOD_HOLD, "action_receipts": [1]}], id="bad-receipts"),
        pytest.param([_GOOD_HOLD, {**_GOOD_HOLD, "key": "d-b"}], id="duplicate-id"),
    ],
)
def test_hold_reader_fails_closed_like_the_merge_hold_store(
    tmp_path: Path, bad: list[object]
) -> None:
    divisions.write_json_list(tmp_path / consolidate_holds.HOLD_STORE, bad)
    with pytest.raises(merge_holds.HoldStoreError):
        merge_holds.load_holds(tmp_path)
    with pytest.raises(consolidate_holds.StateError):
        consolidate_holds.open_hold_ids(tmp_path)


@pytest.mark.parametrize(
    "row",
    [
        pytest.param({**_GOOD_HOLD, "released": "later"}, id="non-numeric-released"),
        pytest.param({**_GOOD_HOLD, "released": 0}, id="released-zero"),
        pytest.param({**_GOOD_HOLD, "source": 7}, id="non-string-source"),
        pytest.param({**_GOOD_HOLD, "source": ""}, id="empty-source"),
        pytest.param({**_GOOD_HOLD, "created": True}, id="bool-created"),
    ],
)
def test_hold_reader_matches_the_store_on_lenient_fields(
    tmp_path: Path, row: dict[str, object]
) -> None:
    divisions.write_json_list(tmp_path / consolidate_holds.HOLD_STORE, [row])
    expected = {
        value
        for hold in merge_holds.load_holds(tmp_path)
        if hold.released is None
        for value in (hold.key, hold.source)
        if value
    }
    assert consolidate_holds.open_hold_ids(tmp_path) == expected


@pytest.mark.parametrize("text", ["{}", "not json"])
def test_hold_reader_rejects_an_unreadable_file(tmp_path: Path, text: str) -> None:
    (tmp_path / consolidate_holds.HOLD_STORE).write_text(text, encoding="utf-8")
    with pytest.raises(merge_holds.HoldStoreError):
        merge_holds.load_holds(tmp_path)
    with pytest.raises(consolidate_holds.StateError):
        consolidate_holds.open_hold_ids(tmp_path)


def test_hold_reader_treats_missing_or_empty_as_no_holds(tmp_path: Path) -> None:
    assert consolidate_holds.open_hold_ids(tmp_path) == set()
    (tmp_path / consolidate_holds.HOLD_STORE).write_text("", encoding="utf-8")
    assert merge_holds.load_holds(tmp_path) == []
    assert consolidate_holds.open_hold_ids(tmp_path) == set()


@pytest.mark.parametrize("prune", [None, 3.0, 0.0])
def test_apply_and_undo_every_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prune: float | None,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    tmp_path = tmp_path / "agent-ops"
    brief_path = tmp_path / "briefs" / f"{DIVISION}.json"
    inbox = tmp_path / "handoffs" / "inbox" / f"{DIVISION}.json"
    legacy = tmp_path / "handoffs" / f"{DIVISION}.json"
    brief = Brief("b-first", DIVISION, "Ready-work check 1", "first", "info", 1)
    b_copy = replace(brief, id="b-second", title="Ready-work check 2", created=2)
    review = _review("h-first", 0, 1)
    h_copy = replace(_review("h-second", 0, 2), created=2, priority="high")
    rows = {
        brief_path: [
            brief.to_dict(),
            {**b_copy.to_dict(), "extra": "preserve"},
            replace(b_copy, id="b-third", created=3).to_dict(),
        ],
        inbox: [review.to_dict(), replace(h_copy, id="h-third", created=3).to_dict()],
        legacy: [h_copy.to_dict()],
    }
    for path, records in rows.items():
        divisions.write_json_list(path, records)
    original = {path: path.read_bytes() for path in rows}
    apply = ("consolidate", "--division", DIVISION, "--apply")
    assert cli.main(apply, now=NOW) == 0
    output = capsys.readouterr().out.splitlines()
    assert output[0] == "Applied 2 group(s)"
    assert divisions.read_json_list(inbox)[0]["priority"] == "high"
    b_merged = brief_from_json(divisions.read_json_list(brief_path)[1])
    h_merged = decode_handoff(divisions.read_json_list(legacy)[0])
    assert b_merged is not None
    assert b_merged.to_dict()["merged_into"] == brief.id
    assert h_merged is not None
    assert h_merged.to_dict()["merged_into"] == review.id
    assert f"{2:040x}" in str(divisions.read_json_list(inbox)[0]["message"])
    ledger = tmp_path / "consolidate" / "receipts.jsonl"
    applied = ledger.read_bytes()
    assert cli.main(apply, now=NOW + 1) == 0
    assert capsys.readouterr().out == "Applied 0 group(s)\n"
    assert ledger.read_bytes() == applied
    assert cli.main(("consolidate", "receipts", "--division", "other"), now=NOW) == 0
    assert capsys.readouterr().out == ""
    if prune is not None:
        summary = garden_prune.run_upkeep(
            tmp_path, now=NOW + 1, policy=garden_prune.PrunePolicy(retention_days=prune)
        )
        expected = 3 if prune == 0 else 2
        assert summary.briefs_archived == summary.handoffs_archived == expected
    for ident in output[1:]:
        undo = ("consolidate", "undo", ident)
        assert cli.main(undo, now=NOW + 2) == 0
        undone = ledger.read_bytes()
        assert cli.main(undo, now=NOW + 3) == 0
        assert ledger.read_bytes() == undone
    assert {path: path.read_bytes() for path in rows} == original
    assert all(
        not path.read_bytes() for path in (tmp_path / "archive").rglob("*.jsonl")
    )


def test_undo_refuses_edited_archive_without_writing(tmp_path: Path) -> None:
    path = tmp_path / "briefs" / f"{DIVISION}.json"
    brief = Brief("b-first", DIVISION, "Identical", "first", "info", 1)
    divisions.write_json_list(
        path, [brief.to_dict(), replace(brief, id="b-copy", created=2).to_dict()]
    )
    [ident] = consolidate_store.apply(tmp_path, DIVISION, brief_from_json, NOW)
    garden_prune.run_upkeep(tmp_path, now=NOW + 1)
    archive = tmp_path / "archive" / "briefs" / f"{DIVISION}.jsonl"
    archive.write_text(archive.read_text().replace('"first"', '"edited"'))
    tracked = [path, archive, tmp_path / "consolidate" / "receipts.jsonl"]
    before = [file.read_bytes() for file in tracked]
    with pytest.raises(consolidate.StateError, match="b-copy"):
        consolidate_undo.undo(tmp_path, ident, NOW + 2)
    assert [file.read_bytes() for file in tracked] == before


def test_undo_recovers_interrupted_cross_file_apply(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    review = _review("h-first", 0, 1)
    survivor = tmp_path / "handoffs" / "inbox" / f"{DIVISION}.json"
    copy = tmp_path / "handoffs" / f"{DIVISION}.json"
    write = divisions_io.write_json_list
    write(survivor, [review.to_dict()])
    write(copy, [_review("h-copy", 0, 2).to_dict()])
    before = [path.read_bytes() for path in (survivor, copy)]

    def interrupted(path: Path, rows: Sequence[Mapping[str, object]]) -> None:
        if path == survivor:
            raise OSError("interrupted")
        write(path, rows)

    with monkeypatch.context() as patch:
        patch.setattr(divisions_io, "write_json_list", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            consolidate_store.apply(tmp_path, DIVISION, brief_from_json, NOW)
    [event] = consolidate_receipts.receipts(tmp_path)
    with pytest.raises(consolidate.StateError, match="Interrupted"):
        consolidate_store.apply(tmp_path, DIVISION, brief_from_json, NOW + 1)
    consolidate_undo.undo(tmp_path, str(event["id"]), NOW + 1)
    assert [path.read_bytes() for path in (survivor, copy)] == before
