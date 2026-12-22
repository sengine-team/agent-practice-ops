"""Generation and failure behavior for archived review evidence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import review_archive
from agent_ops import review_backpressure_io as io

if TYPE_CHECKING:
    import pytest


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = value if isinstance(value, str) else json.dumps(value)
    _ = path.write_text(text, encoding="utf-8")


def _brief(ident: str) -> dict[str, object]:
    return {
        "id": ident,
        "division": "ap",
        "run_id": ident,
        "severity": "decision",
        "summary": "review",
    }


def test_reuses_archives_and_leaves_active_ledgers_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    brief_path = state / "archive/briefs/ap.jsonl"
    decision_path = state / "archive/decisions.jsonl"
    active_decisions = state / "decisions.json"
    _write(brief_path, f"{json.dumps(_brief('arch-old'))}\n")
    _write(decision_path, '{"id":"arch-closed","cleared":1}\n')
    _write(active_decisions, [{"id": "live-open"}])
    original, reads = Path.read_text, []

    def tracked(path: Path, *args: object, **kwargs: object) -> str:
        if path in {brief_path, decision_path, active_decisions}:
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", tracked)
    first = io.load_io("ap", state, None, None)
    assert {row["id"] for row in first[2]} == {"arch-old"}
    assert first[7] == {"arch-closed"}
    assert {brief_path, decision_path, active_decisions} <= set(reads)

    reads.clear()
    second = io.load_io("ap", state, None, None)
    assert second[7] == {"arch-closed"}
    assert active_decisions in reads
    assert brief_path not in reads
    assert decision_path not in reads

    _write(brief_path, f"{json.dumps(_brief('arch-new'))}\n")
    _write(decision_path, '{"id":"arch-new-closed","answer":"yes"}\n')
    _write(active_decisions, [{"id": "live-new", "local_disposition": "done"}])
    reads.clear()
    refreshed = io.load_io("ap", state, None, None)
    assert {row["id"] for row in refreshed[2]} == {"arch-new"}
    assert refreshed[7] == {"arch-new-closed", "live-new"}
    assert {brief_path, decision_path, active_decisions} <= set(reads)


def test_failed_load_stays_uncached_then_reuses_verified_content(
    tmp_path: Path,
) -> None:
    path = tmp_path / "archive.jsonl"
    _write(path, "[]")
    calls = 0

    def unreliable(_: Path) -> tuple[str, ...] | None:
        nonlocal calls
        calls += 1
        return None if calls == 1 else ("ok",)

    cache = review_archive.ArchiveCache(unreliable)
    assert cache.rows(path) == []
    assert cache.rows(path) == ["ok"]
    assert cache.rows(path) == ["ok"]
    assert calls == 2


def test_oversized_file_stays_out_of_the_reuse_index(tmp_path: Path) -> None:
    path = tmp_path / "archive.jsonl"
    _write(path, "[]")
    calls = 0

    def load(_: Path) -> tuple[str, ...]:
        nonlocal calls
        calls += 1
        return ("ok",)

    cache = review_archive.ArchiveCache(load, file_bytes=1, total_bytes=2)
    assert cache.rows(path) == ["ok"]
    assert cache.rows(path) == ["ok"]
    assert calls == 2


def test_many_rows_stay_out_of_the_reuse_index(tmp_path: Path) -> None:
    path = tmp_path / "archive.jsonl"
    _write(path, "[]")
    calls = 0

    def load(_: Path) -> tuple[str, ...]:
        nonlocal calls
        calls += 1
        return "first", "second"

    cache = review_archive.ArchiveCache(load, items=1)
    assert cache.rows(path) == ["first", "second"]
    assert cache.rows(path) == ["first", "second"]
    assert calls == 2


def test_nonregular_archive_does_not_call_the_loader(tmp_path: Path) -> None:
    path = tmp_path / "archive.jsonl"
    path.mkdir()
    calls = 0

    def load(_: Path) -> tuple[str, ...]:
        nonlocal calls
        calls += 1
        return ("unexpected",)

    assert review_archive.ArchiveCache(load).rows(path) == []
    assert calls == 0
