"""Apply one consolidation pass and undo it."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import consolidate_store, consolidate_undo, divisions
from agent_ops.brief_records import Brief, brief_from_json

if TYPE_CHECKING:
    from pathlib import Path


def test_undo_restores_bytes(tmp_path: Path) -> None:
    path = tmp_path / "briefs" / "agent-practice.json"
    brief = Brief("b-first", "agent-practice", "Same notice", "x", "info", 1)
    copy = replace(brief, id="b-copy", created=2)
    divisions.write_json_list(
        path, [brief.to_dict(), {**copy.to_dict(), "extra": "kept"}]
    )
    before = path.read_bytes()

    [receipt] = consolidate_store.apply(
        tmp_path, "agent-practice", brief_from_json, 100_000.0
    )
    assert path.read_bytes() != before
    consolidate_undo.undo(tmp_path, receipt, 100_001.0)

    assert path.read_bytes() == before
