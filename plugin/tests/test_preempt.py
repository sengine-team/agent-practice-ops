"""Unit tests for the priority preemption leaf store, checkpoint hook rules, and formatter."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import preempt_format, preempt_hook, preempt_store
from agent_ops.preempt_store import PreemptedDispatch, PreemptedRun, PreemptionRecord

if TYPE_CHECKING:
    from pathlib import Path


def _sample_record(
    pid: str = "p-20261215-1500-a1b2", *, trigger_id: str = "q-1"
) -> PreemptionRecord:
    return PreemptionRecord(
        id=pid,
        below="high",
        cutoff_rank=0,
        reason="high-priority fix",
        created_at=100.0,
        trigger_id=trigger_id,
        divisions=("books", "media"),
        runs=(PreemptedRun("r-media-1", "draining"),),
        dispatches=(
            PreemptedDispatch(
                "d-books-1", "books", "/srv/books", "ao-books-1", "w1:p2"
            ),
        ),
    )


def test_store_round_trip_dedup_bind_and_atomic_pop() -> None:
    assert preempt_store.load_records() == []
    rec = _sample_record()
    saved, created = preempt_store.append_record(rec)
    assert created
    assert saved == rec
    assert preempt_store.load_records() == [rec]

    # Duplicate trigger_id is deduplicated under the store lock.
    dup, created_dup = preempt_store.append_record(replace(rec, id="p-duplicate"))
    assert not created_dup
    assert dup.id == rec.id

    # Manual preemptions with empty trigger_id are allowed alongside triggered ones.
    manual = _sample_record("p-manual-1", trigger_id="")
    _, created_manual = preempt_store.append_record(manual)
    assert created_manual
    assert len(preempt_store.load_records()) == 2

    # Binding a launched dispatch_id updates the matching trigger record.
    assert preempt_store.bind_dispatch_id("q-1", "d-hotfix-1")
    assert not preempt_store.bind_dispatch_id("q-1", "d-hotfix-1")
    loaded = {r.id: r for r in preempt_store.load_records()}
    assert loaded[rec.id].dispatch_id == "d-hotfix-1"

    # Atomic pop_matching removes only selected IDs.
    removed, remaining = preempt_store.pop_matching(
        lambda rows: [r.id for r in rows if r.trigger_id == "q-1"]
    )
    assert [r.id for r in removed] == [rec.id]
    assert [r.id for r in remaining] == [manual.id]
    assert [r.id for r in preempt_store.load_records()] == [manual.id]


def test_store_handles_corrupt_or_missing_files_gracefully(tmp_path: Path) -> None:
    del tmp_path
    path = preempt_store.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text("{not valid json", encoding="utf-8")
    assert preempt_store.load_records() == []
    _ = path.write_text('[{"id": "", "below": "high"}, "bad"]', encoding="utf-8")
    assert preempt_store.load_records() == []


def test_checkpoint_hook_allows_safe_subcommands_and_denies_mutating_ones() -> None:
    rec = _sample_record()
    _, _ = preempt_store.append_record(rec)

    env = {"AGENT_OPS_DISPATCH_ID": "d-books-1"}
    assert preempt_hook.is_dispatch_preempted(env)
    assert not preempt_hook.is_dispatch_preempted({"AGENT_OPS_DISPATCH_ID": "d-other"})
    assert not preempt_hook.is_dispatch_preempted({})

    assert preempt_hook.dispatch_checkpoint_reason(env, may_checkpoint=True) == ""
    reason = preempt_hook.dispatch_checkpoint_reason(env, may_checkpoint=False)
    assert "d-books-1" in reason
    assert "Commit your WIP" in reason

    for allowed in (
        "agent-ops status",
        "agent-ops list",
        "agent-ops events",
        "agent-ops release",
        "agent-ops pause --status",
        "/usr/local/bin/agent-ops pause --status --json",
    ):
        assert preempt_hook.checkpoint_agent_ops(allowed)

    for denied in (
        "",
        "agent-ops brief add --division books --title 'gate: pass' --summary ok",
        "agent-ops resume --preempted",
        "agent-ops dispatch books 'more work'",
        "agent-ops pause --below high --status",
        "agent-ops status && rm -rf /",
        "pytest",
    ):
        assert not preempt_hook.checkpoint_agent_ops(denied)


def test_format_summary_and_status() -> None:
    assert preempt_format.format_status([]) == ["No active preemptions."]
    rec = replace(_sample_record(), dispatch_id="d-hotfix-1")
    line = preempt_format.summary_line(rec, prefix="Preempted")
    assert "Preempted below high (p-20261215-1500-a1b2):" in line
    assert "divisions=books,media" in line
    assert "runs=r-media-1(draining)" in line
    assert "dispatches=d-books-1" in line
    status = preempt_format.format_status([rec])
    assert status == [
        "Active below high (p-20261215-1500-a1b2): divisions=books,media runs=r-media-1(draining) dispatches=d-books-1 trigger=q-1 dispatch=d-hotfix-1"
    ]
