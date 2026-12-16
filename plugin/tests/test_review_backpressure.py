"""Tests for ``agent_ops.review_backpressure`` config parsing and counting."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops.review_backpressure import (
    DEFAULT_MAX_PENDING_REVIEW,
    BackpressureConfig,
    PendingReviewCounts,
    check_backpressure,
    count_pending_review,
    load_config,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(json.dumps(payload), encoding="utf-8")


def _wt(dispatch_id: str, division: str, status: str = "active") -> dict[str, object]:
    return {
        "dispatch_id": dispatch_id,
        "division": division,
        "repo": "/repo",
        "worktree": f"/repo/.worktrees/{dispatch_id}",
        "branch": f"dispatch/{dispatch_id}",
        "base_commit": "a" * 40,
        "created_at": 1_700_000_000.0,
        "status": status,
    }


def _brief(
    brief_id: str,
    division: str,
    *,
    severity: str = "decision",
    run_id: str = "",
    summary: str = "needs review",
    resolved: float | None = None,
) -> dict[str, object]:
    return {
        "id": brief_id,
        "division": division,
        "title": "review item",
        "summary": summary,
        "severity": severity,
        "run_id": run_id,
        "created": 1_700_000_010.0,
        "resolved": resolved,
    }


def test_load_config_defaults_overrides_and_invalid_values(tmp_path: Path) -> None:
    missing = load_config(tmp_path / "missing.toml")
    assert missing == BackpressureConfig(DEFAULT_MAX_PENDING_REVIEW, {})
    assert missing.limit_for("agent-practice") == 5

    broken = tmp_path / "broken.toml"
    _ = broken.write_text("[backpressure\nmax_pending_review = ", encoding="utf-8")
    assert load_config(broken).default_limit == DEFAULT_MAX_PENDING_REVIEW

    cfg_path = tmp_path / "config.toml"
    _ = cfg_path.write_text(
        "[backpressure]\nmax_pending_review = 4\n"
        "[backpressure.divisions]\nagent-practice = 2\nsystem = 0\n"
        "bad-bool = true\nbad-neg = -1\n"
        "[backpressure.media]\nmax_pending_review = 7\n",
        encoding="utf-8",
    )
    loaded = load_config(cfg_path)
    assert loaded.default_limit == 4
    assert loaded.limit_for("agent-practice") == 2
    assert loaded.limit_for("system") == 0
    assert loaded.limit_for("media") == 7
    assert loaded.limit_for("bad-bool") == 4
    assert loaded.limit_for("bad-neg") == 4
    assert loaded.limit_for("other") == 4


def test_count_pending_review_classifies_and_deduplicates(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    _write_json(
        state_dir / "dispatch-worktrees.json",
        [
            _wt("d-inflight", "agent-practice"),
            _wt("d-heartbeat", "agent-practice"),
            _wt("d-done", "agent-practice"),
            _wt("d-conflict", "agent-practice", "conflict"),
            _wt("d-merged", "agent-practice", "merged"),
            _wt("d-other", "system"),
        ],
    )
    hb = "Worker d-heartbeat ended a turn without filing a manual brief. Completion is unconfirmed."
    _write_json(
        state_dir / "briefs" / "agent-practice.json",
        [
            _brief(
                "b-hb",
                "agent-practice",
                severity="info",
                run_id="d-heartbeat",
                summary=hb,
            ),
            _brief(
                "b-pass",
                "agent-practice",
                severity="info",
                run_id="d-done",
                summary="gate: pass",
            ),
            _brief("b-dup", "agent-practice", severity="blocker", run_id="d-conflict"),
            _brief("b-open-dec", "agent-practice", severity="decision"),
            _brief("b-open-blk", "agent-practice", severity="blocker"),
            _brief("b-open-info", "agent-practice", severity="info"),
            _brief(
                "b-closed",
                "agent-practice",
                severity="decision",
                resolved=1_700_000_020.0,
            ),
        ],
    )
    counts = count_pending_review("agent-practice", state_dir=state_dir)
    assert counts == PendingReviewCounts(
        done_unmerged=2, in_flight=2, open_review_briefs=2
    )
    assert counts.total == 6
    assert count_pending_review("system", state_dir=state_dir) == PendingReviewCounts(
        0, 1, 0
    )


def test_check_backpressure_blocks_resumes_and_disables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg" / "agent-ops"
    cfg_dir.mkdir(parents=True)
    _ = (cfg_dir / "config.toml").write_text(
        "[backpressure]\nmax_pending_review = 2\n[backpressure.divisions]\ndisabled-div = 0\n",
        encoding="utf-8",
    )
    state_dir = tmp_path / "state"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state_dir))

    _write_json(
        state_dir / "dispatch-worktrees.json",
        [
            _wt("d-alpha", "agent-practice"),
            _wt("d-beta", "agent-practice", "conflict"),
            _wt("d-gamma", "disabled-div"),
            _wt("d-delta", "disabled-div"),
        ],
    )

    held = check_backpressure("agent-practice")
    assert not held.admitted
    assert held.counts.total == 2
    assert "review backpressure held agent-practice: 2/2 pending" in held.reason()

    disabled = check_backpressure("disabled-div")
    assert disabled.admitted
    assert disabled.limit == 0
    assert "disabled" in disabled.reason()

    _write_json(
        state_dir / "dispatch-worktrees.json",
        [
            _wt("d-alpha", "agent-practice", "merged"),
            _wt("d-beta", "agent-practice", "conflict"),
        ],
    )
    resumed = check_backpressure("agent-practice")
    assert resumed.admitted
    assert resumed.counts.total == 1
    assert "review backpressure ok for agent-practice: 1/2 pending" in resumed.reason()
