"""Verify handoff completion against the required rollout evidence."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from agent_ops import (
    handoff_records,
    handoff_rollout,
    handoff_store,
    handoffs,
)


def test_live_handoff_requires_matching_evidence_per_host() -> None:
    job = handoffs.add_handoff(
        handoffs.HandoffInput(
            "ap", "install", "deliver", live_hosts=("tower", "laptop")
        )
    )

    sha = "a" * 40
    for host in job.live_hosts:
        for step in handoff_rollout.STAGES:
            assert handoffs.mark_done(job.id) is None
            assert (
                handoff_store.update_handoff(
                    job.id,
                    lambda h, name=host, stage=step: handoff_rollout.record(
                        h,
                        name,
                        stage,
                        sha,
                        json.dumps(
                            {"host": name, "revision": sha, "checks": {"live": True}}
                        ),
                    ),
                )
                is not None
            )
    saved = handoffs.find_handoff(job.id)
    assert saved is not None
    assert len(saved.rollout) == 6
    with pytest.raises(handoff_rollout.RolloutError):
        handoff_rollout.record(saved, "tower", "verified", "b" * 40, "wrong version")
    assert not handoff_rollout.complete(
        handoff_rollout.record(saved, "tower", "merged", "b" * 40, "rebuild")
    )
    assert handoffs.mark_done(job.id) is not None


def test_existing_handoff_requires_every_declared_live_check() -> None:
    order = handoffs.add_handoff(handoffs.HandoffInput("ap", "install", "deploy"))
    job = handoff_rollout.require(order, ["tower"], ["active", "enabled"])
    assert not handoff_rollout.complete(job)
    sha = "b" * 40
    for stage in ("merged", "installed"):
        job = handoff_rollout.record(job, "tower", stage, sha, "receipt")
    for invalid in (
        "text",
        json.dumps({"host": "tower", "revision": sha, "checks": {"active": True}}),
    ):
        with pytest.raises(handoff_rollout.RolloutError):
            _ = handoff_rollout.record(job, "tower", "verified", sha, invalid)
    evidence = json.dumps(
        {"host": "tower", "revision": sha, "checks": {"active": True, "enabled": True}}
    )
    job = handoff_rollout.record(job, "tower", "verified", sha, evidence)
    assert handoff_rollout.complete(job)
    for bad in (
        "invalid",
        "tower installed invalid receipt",
        f"tower verified {sha} bad",
    ):
        assert not handoff_rollout.complete(replace(job, rollout=(*job.rollout, bad)))
    assert not handoff_rollout.complete(
        handoff_rollout.require(job, ["tower"], ["resumed"])
    )


@pytest.mark.parametrize("field", ["live_hosts", "live_checks", "rollout"])
@pytest.mark.parametrize("value", [None, "bad", ["valid", 2], [""]])
def test_reject_damaged_rollout_metadata(field: str, value: object) -> None:
    raw = handoff_records.Handoff(
        "ap", "install", "deploy", id="test", created=1
    ).to_dict()
    raw[field] = value
    job = handoff_records.decode_handoff(raw)
    assert job is not None
    assert job.damaged_rollout
    assert not handoff_rollout.complete(job)
    assert job.to_dict()[field] == value
