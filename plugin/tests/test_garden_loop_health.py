"""Tests for ``agent_ops.garden_loop_health`` 7d path-churn and TTFF detectors."""

from __future__ import annotations

import json
import os
import subprocess
from typing import TYPE_CHECKING

import pytest
from agent_ops.garden_loop_health import (
    PathChurnFinding,
    TtffSummary,
    compute_ttff,
    detect_path_churn,
    scan_loop_health,
)

if TYPE_CHECKING:
    from pathlib import Path

_NOW = 1_797_400_000.0
_DAY = 86400.0


def _git(repo: Path, *args: str, stamp: float | None = None) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@e"}
    env.update({"GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@e"})
    if stamp is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{int(stamp)} +0000"
    cmd = ["git", "-C", str(repo), *args]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "master")
    for name in ("hot.py", "once.py", "old.py"):
        _ = (repo / name).write_text("v1\n", encoding="utf-8")
    _git(repo, "add", ".", stamp=_NOW - 12 * _DAY)
    _git(repo, "commit", "-m", "init", stamp=_NOW - 12 * _DAY)


def _commit(repo: Path, name: str, body: str, msg: str, stamp: float) -> None:
    _ = (repo / name).write_text(body, encoding="utf-8")
    _git(repo, "add", name, stamp=stamp)
    _git(repo, "commit", "-m", msg, stamp=stamp)


def _brief(
    bid: str, title: str, summary: str, sev: str, run_id: str, ts: float
) -> dict[str, object]:
    return {
        "id": bid,
        "division": "ap",
        "title": title,
        "summary": summary,
        "severity": sev,
        "run_id": run_id,
        "created": ts,
    }


def _wt(
    did: str, repo: str, ts: float, conflicts: list[str] | None = None
) -> dict[str, object]:
    return {
        "dispatch_id": did,
        "division": "ap",
        "repo": repo,
        "created_at": ts,
        "conflict_files": conflicts or [],
    }


def test_detect_path_churn_reverts_ledger_and_worktrees(tmp_path: Path) -> None:
    repo = tmp_path / "demo"
    _init_repo(repo)
    _commit(repo, "old.py", "v2\n", 'Revert "old 1"', _NOW - 10 * _DAY)
    _commit(repo, "old.py", "v3\n", 'Revert "old 2"', _NOW - 9 * _DAY)
    _commit(repo, "hot.py", "v2\n", 'Revert "hot"', _NOW - 2 * _DAY)
    _commit(repo, "once.py", "v2\n", 'Revert "once"', _NOW - _DAY)

    ledger = repo / ".git" / "agent-ops" / "r-test" / "ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    rows = [
        {"time": _NOW - _DAY, "kind": "collision", "paths": ["hot.py"]},
        {"time": _NOW - 9 * _DAY, "kind": "collision", "paths": ["once.py"]},
        {"time": _NOW - _DAY, "kind": "merge-failed", "conflict_files": ["shared.py"]},
    ]
    _ = ledger.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )

    st = tmp_path / "state"
    st.mkdir()
    wt = [_wt("d-c1", str(repo), _NOW - 3 * _DAY, ["hot.py", "shared.py"])]
    _ = (st / "dispatch-worktrees.json").write_text(json.dumps(wt), encoding="utf-8")
    assert detect_path_churn([repo], state_dir=st, now=_NOW) == (
        PathChurnFinding("demo", "hot.py", reversals=1, conflicts=2),
        PathChurnFinding("demo", "shared.py", reversals=0, conflicts=2),
    )


def test_detect_path_churn_ignores_revert_lines_in_commit_bodies(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "demo"
    _init_repo(repo)
    body = "plans: apply review\n\nRevert the Relates-to edit so plan-lint passes."
    _commit(repo, "hot.py", "v2\n", body, _NOW - 2 * _DAY)
    _commit(repo, "hot.py", "v3\n", "revert: hot tweak", _NOW - _DAY)
    st = tmp_path / "state"
    st.mkdir()
    wt = [_wt("d-c1", str(repo), _NOW - 3 * _DAY, ["hot.py"])]
    _ = (st / "dispatch-worktrees.json").write_text(json.dumps(wt), encoding="utf-8")
    assert detect_path_churn([repo], state_dir=st, now=_NOW) == (
        PathChurnFinding("demo", "hot.py", reversals=1, conflicts=1),
    )
    _git(repo, "reset", "--hard", "HEAD~1")
    assert detect_path_churn([repo], state_dir=st, now=_NOW) == ()


def test_compute_ttff_percentiles_and_earliest_brief(tmp_path: Path) -> None:
    st = tmp_path / "state"
    for sub in ("dispatches", "briefs", "archive/briefs"):
        (st / sub).mkdir(parents=True)

    wts = [
        _wt("d-fast", "/r", _NOW - 500.0),
        _wt("d-mid", "/r", _NOW - 1000.0),
        _wt("d-old", "/r", _NOW - 10 * _DAY),
    ]
    _ = (st / "dispatch-worktrees.json").write_text(json.dumps(wts), encoding="utf-8")
    slow = st / "dispatches" / "d-slow.json"
    _ = slow.write_text(json.dumps({"dispatch_id": "d-slow"}), encoding="utf-8")
    os.utime(slow, (_NOW - 2000.0, _NOW - 2000.0))

    briefs = [
        _brief(
            "b1", "Dispatched worker ended a turn", "h", "blocker", "d-fast", _NOW - 490
        ),
        _brief("b2", "gate: pass", "ok", "info", "d-fast", _NOW - 480),
        _brief("b3", "gate: fail ruff", "lint", "blocker", "d-fast", _NOW - 440),
        _brief("b4", "second fail", "later", "blocker", "d-fast", _NOW - 300),
        _brief("b5", "Merge conflict", "c", "decision", "d-slow", _NOW - 1400),
        _brief(
            "b6", "gate: fail old", "old", "blocker", "d-old", _NOW - 10 * _DAY + 30
        ),
    ]
    _ = (st / "briefs" / "ap.json").write_text(json.dumps(briefs), encoding="utf-8")
    arch = _brief("b7", "Archived", "gate: fail pytest", "info", "d-mid", _NOW - 820)
    _ = (st / "archive" / "briefs" / "ap.jsonl").write_text(
        json.dumps(arch) + "\n", encoding="utf-8"
    )

    got = compute_ttff(state_dir=st, now=_NOW)
    assert got.sample_count == 3
    assert got.min_seconds == pytest.approx(60.0)
    assert got.p50_seconds == pytest.approx(180.0)
    assert got.p90_seconds == pytest.approx(516.0)
    assert got.max_seconds == pytest.approx(600.0)


def test_scan_loop_health_empty_and_formatted(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    quiet = scan_loop_health([], state_dir=empty, now=_NOW)
    assert quiet.path_churn == ()
    assert quiet.ttff == TtffSummary(0, None, None, None, None)
    assert quiet.finding_lines() == ()
    assert quiet.markdown_section() == ""

    repo = tmp_path / "app"
    _init_repo(repo)
    _commit(repo, "hot.py", "v2\n", 'Revert "first"', _NOW - 2 * _DAY)
    _commit(repo, "hot.py", "v3\n", 'Revert "second"', _NOW - _DAY)
    report = scan_loop_health([repo], state_dir=empty, now=_NOW)
    want = "loop-health: repeated churn in app:hot.py (reversals=2, conflicts=0, 7d)"
    assert report.finding_lines() == (want,)
    assert "## Loop Health (7d)" in report.markdown_section()
    assert "app:hot.py" in report.markdown_section()
