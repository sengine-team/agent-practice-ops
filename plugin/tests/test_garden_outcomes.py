"""Tests for ``garden_outcomes`` revert rate and division responsiveness metrics."""

from __future__ import annotations

import json
import os
import subprocess
from typing import TYPE_CHECKING

from agent_ops import garden, garden_outcomes
from agent_ops.commands import CommandResult
from agent_ops.garden_scan import default_exec

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _git(repo: Path, *args: str, ts: int | None = None) -> None:
    env = dict(os.environ)
    if ts is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{ts} +0000"
    cmd = ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@x", *args]
    assert (
        subprocess.run(cmd, env=env, check=False, capture_output=True).returncode == 0
    )


def _write(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")


def _b(bid: str, div: str, sev: str, c: float, r: float) -> dict[str, object]:
    return {
        "id": bid,
        "division": div,
        "title": "T",
        "summary": "s",
        "severity": sev,
        "created": c,
        "resolved": r,
    }


def _h(hid: str, div: str, c: float, dl: float, dn: float) -> dict[str, object]:
    return {
        "id": hid,
        "division": div,
        "title": "H",
        "message": "m",
        "created": c,
        "delivered": dl,
        "done": dn,
    }


def test_outcomes_empty_returns_base_unchanged(tmp_path: Path) -> None:
    base = "# Garden Digest\n"
    scope = garden_outcomes.OutcomeScope((tmp_path,), tmp_path / "state", 1000.0)
    out = garden_outcomes.append_markdown(base, scope, lambda *_: CommandResult(0))
    assert out == base


def test_outcomes_single_record_and_ignores_info_briefs(tmp_path: Path) -> None:
    state = tmp_path / "state"
    _write(
        state / "briefs/alpha.json",
        [
            _b("b-1", "alpha", "decision", 1000, 1090),
            _b("b-2", "alpha", "info", 1000, 1600),
        ],
    )
    _write(state / "handoffs/alpha.json", [_h("h-1", "alpha", 1000, 1045, 4645)])
    scope = garden_outcomes.OutcomeScope((), state, 1000.0, now=5000.0)
    out = garden_outcomes.append_markdown(
        "# Digest\n", scope, lambda *_: CommandResult(0)
    )
    want = "- division alpha: briefs p50=1.5m p90=1.5m (n=1); handoff delivery p50=45s p90=45s (n=1); handoff done p50=1h p90=1h (n=1)"
    assert "## Outcomes" in out
    assert want in out


def test_outcomes_percentiles_and_window_filtering(tmp_path: Path) -> None:
    state = tmp_path / "state"
    ds = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110]
    bs = [
        _b(f"b-{i}", "ops", "blocker" if i % 2 else "decision", 2000, 2000 + d)
        for i, d in enumerate(ds)
    ]
    _write(state / "briefs/ops.json", [*bs, _b("b-old", "ops", "decision", 100, 500)])
    hs = [
        _h(f"h-{i}", "ops", 2000, 2000 + d, 2000 + d + d * 60) for i, d in enumerate(ds)
    ]
    _write(state / "handoffs/inbox/ops.json", hs)
    scope = garden_outcomes.OutcomeScope((), state, 1500.0, now=10000.0)
    out = garden_outcomes.append_markdown(
        "# Digest\n", scope, lambda *_: CommandResult(0)
    )
    assert "briefs p50=1m p90=1.7m (n=11)" in out
    assert "handoff delivery p50=1m p90=1.7m (n=11)" in out
    assert "handoff done p50=1h p90=1.7h (n=11)" in out


def test_outcomes_revert_rate_counts_only_inside_window(tmp_path: Path) -> None:
    repo = tmp_path / "demo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "commit", "-qm", "initial", "--allow-empty", ts=1_700_000_000)
    _git(repo, "commit", "-qm", 'Revert "old"', "--allow-empty", ts=1_700_000_100)
    _git(repo, "commit", "-qm", "feat: inside", "--allow-empty", ts=1_700_001_000)
    _git(
        repo,
        "commit",
        "-qm",
        'Revert "feat: inside"',
        "--allow-empty",
        ts=1_700_001_200,
    )
    scope = garden_outcomes.OutcomeScope((repo,), tmp_path / "state", 1_700_000_500.0)
    out = garden_outcomes.append_markdown("# Digest\n", scope, default_exec)
    assert "- repo demo: revert rate 1/2 (50.0%)" in out


def test_run_garden_appends_outcomes_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("AGENT_RUNS_BIN_DIR", str(tmp_path / "bin"))
    repo = tmp_path / "demo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "commit", "-qm", 'Revert "oops"', "--allow-empty", ts=1_700_001_000)
    opts = garden.GardenOptions(since="1h", repos=(repo,), dry_run=True)
    digest = garden.run_garden(
        opts,
        now=1_700_002_000.0,
        events_path=tmp_path / "m",
        nightly_dir=tmp_path / "m",
        exec_fn=default_exec,
    )
    assert "## Outcomes" in digest.markdown
    assert "- repo demo: revert rate 1/1 (100.0%)" in digest.markdown
