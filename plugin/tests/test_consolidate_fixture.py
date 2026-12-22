"""Replay an invented queue sample and count what consolidation leaves open."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from agent_ops import (
    consolidate,
    consolidate_store,
    consolidate_undo,
    divisions,
    merge_holds,
)
from agent_ops.brief_records import brief_from_json

_FIXTURE = Path(__file__).parent / "fixtures" / "consolidate"
_DIVISION = "agent-practice"
_NOW = 100_000.0
_FILES = (f"briefs/{_DIVISION}.json", f"handoffs/inbox/{_DIVISION}.json")


def _seed(root: Path) -> dict[str, bytes]:
    for name in _FILES:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        sample = _FIXTURE / Path(name).parts[0] / target.name
        # Rewritten in the store's layout, so undo can be compared byte for byte.
        divisions.write_json_list(target, divisions.read_json_list(sample))
    _ = merge_holds.add_hold(
        merge_holds.new_hold("b-held", "path-churn", "lead", source="path-churn"),
        state_dir=root,
    )
    return {name: (root / name).read_bytes() for name in _FILES}


def _rows(root: Path, name: str) -> dict[str, object]:
    return {str(row["id"]): row for row in divisions.read_json_list(root / name)}


def _protected(root: Path) -> dict[str, object]:
    rows = {**_rows(root, _FILES[0]), **_rows(root, _FILES[1])}
    marks = ("b-decision", "b-blocker", "b-gate", "b-held", "b-fresh")
    marks += ("h-bound", "h-fresh", "garden-sprawl-")
    return {ident: row for ident, row in rows.items() if ident.startswith(marks)}


def test_fixture_counts_by_rule(tmp_path: Path) -> None:
    before = _seed(tmp_path)
    assert [len(_rows(tmp_path, name)) for name in _FILES] == [100, 200]
    kept = _protected(tmp_path)

    groups = consolidate.plan(tmp_path, brief_from_json, now=_NOW)
    merged: Counter[str] = Counter()
    survivors: Counter[str] = Counter()
    for group in groups:
        merged[group.key.rule] += group.before
        survivors[group.key.rule] += group.before - len(group.copies)
    assert {rule: (merged[rule], survivors[rule]) for rule in merged} == {
        "class-finding": (122, 32),
        "garden-escalation": (24, 6),
        "guardrail-dispatched": (6, 2),
        "ready-work": (24, 13),
        "exact": (50, 15),
    }

    receipts = consolidate_store.apply(tmp_path, _DIVISION, brief_from_json, _NOW)
    assert _protected(tmp_path) == kept
    applied = {name: (tmp_path / name).read_bytes() for name in _FILES}
    again = consolidate_store.apply(tmp_path, _DIVISION, brief_from_json, _NOW)
    assert again == []
    assert {name: (tmp_path / name).read_bytes() for name in _FILES} == applied

    for receipt in reversed(receipts):
        consolidate_undo.undo(tmp_path, receipt, _NOW + 1)
    assert {name: (tmp_path / name).read_bytes() for name in _FILES} == before
