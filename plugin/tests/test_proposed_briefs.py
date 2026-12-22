"""Intake decisions share the live and archived Agent Practice brief ledger."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from agent_ops import brief_proposals, briefs, cli, desk_hook, divisions, garden_prune


def _proposal(number: int, source: str = "books") -> briefs.BriefInput:
    return briefs.BriefInput(
        "agent-practice",
        "Same title",
        "requests/one.md age 9d. Accept for build, Investigate, Reject-Defer",
        key=f"intake-proposed:original:request-{number}",
        source_division=source,
        repo="/original",
        backfill=True,
    )


def test_concurrent_retry_and_archived_move() -> None:
    wakes: list[str] = []

    def wake(_division: str, reason: str) -> str:
        wakes.append(reason)
        return ""

    desk_hook.register(wake)
    item = _proposal(1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, retry = pool.map(briefs.add_brief, (item, item))
    assert first == retry
    assert len(wakes) == 1
    assert not brief_proposals.proposed_dispositions()
    moved = replace(item, title="Renamed", repo="/moved", summary="Now new:request-1")
    assert briefs.add_brief(moved) == first
    closed = briefs.resolve_brief(first.id)
    assert closed
    assert briefs.add_brief(moved) == closed
    upkeep = garden_prune.run_upkeep(divisions.state_path(), now=first.created + 10)
    assert upkeep.briefs_archived == 1
    assert briefs.add_brief(moved) == closed
    assert len(wakes) == 1
    assert brief_proposals.proposed_dispositions() == {"original:request-1"}


def test_backfill_and_immediate_are_independent() -> None:
    sizes = {"data-engine": 125, "homelab": 8, "scans": 5, "agent-practice": 1}
    batch = [
        _proposal(i, source) for source, size in sizes.items() for i in range(size)
    ]
    batch = [replace(item, key=f"{item.key}:{item.source_division}") for item in batch]
    for _ in range(2):
        full = 0
        for item in batch:
            try:
                _ = briefs.add_brief(item)
            except brief_proposals.BackfillFull:
                full += 1
        assert full == 123
        assert len(briefs.list_briefs()) == 16
    _ = briefs.add_brief(replace(batch[10], backfill=False))
    first = briefs.add_brief(batch[0])
    assert briefs.resolve_brief(first.id)
    assert briefs.add_brief(batch[5]).key == batch[5].key
    with pytest.raises(brief_proposals.BackfillFull):
        _ = briefs.add_brief(batch[6])


def test_proposed_cli(capsys: pytest.CaptureFixture[str]) -> None:
    args = [
        "brief",
        "add",
        "--repo=/repo",
        "--title=Same",
        "--summary=Source",
        "--source-division=books",
        "--backfill",
    ]
    for i in range(6):
        code = cli.main([*args, f"--key=intake-proposed:ns:{i}"])
        assert code == (3 if i == 5 else 0)
    _ = capsys.readouterr()
    assert cli.main(["brief", "list", "--for-oversee"]) == 0
    assert capsys.readouterr().out.count("source=books") == 5
    assert cli.main([*args, "--key=invalid"]) != 0
    assert cli.main([*args, "--key=intake-proposed:ns:7", "--severity=info"]) != 0


def test_ledger_failure_and_owner_answer() -> None:
    item = _proposal(1)
    brief = briefs.add_brief(item)
    root = divisions.state_path()
    row = {"source": "brief", "id": brief.id, "answer": "Investigate"}
    divisions.write_json_list(root / "decisions.json", [row])
    assert brief_proposals.proposed_dispositions() == {"original:request-1"}
    ledger = root / "briefs" / "agent-practice.json"
    _ = ledger.write_text("broken", encoding="utf-8")
    with pytest.raises(ValueError, match="Expecting value"):
        _ = briefs.add_brief(item)
    assert ledger.read_text(encoding="utf-8") == "broken"
