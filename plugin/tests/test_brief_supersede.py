"""Ready-work retirement, deferral reuse and Garden finding routing."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import (
    brief_garden_digest,
    briefs,
    cli,
    desk_hook,
    division_pause,
    garden,
    garden_repos,
    handoffs,
)
from agent_ops.brief_records import INTEGRATION_BLOCKER_PREFIX
from agent_ops.garden_scan import RepoScan

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _ready(title: str, now: float, division: str = "alpha") -> briefs.Brief:
    item = briefs.BriefInput(division, title, "waiting on dispatch", "decision")
    return briefs.add_brief(item, now=now)


def test_newer_ready_work_check_retires_older_ones_in_its_division(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    first = _ready("Ready-work check h-1 deferred", 1.0)
    other = _ready("Ready-work check h-9 deferred", 1.5, division="beta")
    second = _ready("Ready-work check h-2 deferred", 2.0)

    open_ids = {b.id for b in briefs.list_briefs()}
    assert open_ids == {other.id, second.id}
    (retired,) = [
        b for b in briefs.list_briefs(include_resolved=True) if b.id == first.id
    ]
    assert (retired.resolved, retired.merged_into) == (2.0, second.id)


def test_digest_collapses_stored_ready_work_and_deferral_repeats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    blocker = briefs.Brief(
        id="b-1",
        division="alpha",
        title=f"{INTEGRATION_BLOCKER_PREFIX}app",
        summary="checkout on `topic`",
        severity="blocker",
        created=1.0,
        repo="app",
    )
    stored = [
        blocker,
        replace(blocker, id="b-2", created=2.0),
        briefs.Brief("b-3", "alpha", "Ready-work check h-1", "old", "decision", 3.0),
        briefs.Brief("b-4", "alpha", "Ready-work check h-2", "new", "decision", 4.0),
    ]
    md = brief_garden_digest.render_garden_markdown("d", "24h", stored, [], {})
    assert "Ready-work check h-2** (+1 earlier) (b-4)" in md
    assert "h-1" not in md
    assert md.count(INTEGRATION_BLOCKER_PREFIX) == 1
    assert "(+1 earlier) (b-2)" in md
    assert "2 superseded" in md


def test_garden_routes_fresh_findings_to_division_inboxes_and_wakes_desks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("AGENT_OPS_NIGHTLY_REVIEW_DIR", str(tmp_path / "missing"))
    cfg = tmp_path / "config/agent-ops/config.toml"
    cfg.parent.mkdir(parents=True)
    _ = cfg.write_text(
        '[divisions.alpha]\nshort = "a"\nrepo_prefixes = ["alpha-"]\n'
        '[divisions.paused]\nshort = "p"\nrepo_prefixes = ["paused-"]\n',
        encoding="utf-8",
    )
    _ = division_pause.change(["paused"], pause=True, now=100.0)
    repos = (tmp_path / "alpha-app", tmp_path / "paused-app")
    for repo in repos:
        (repo / ".git").mkdir(parents=True)
        (repo / "agent-practice-sprawl.toml").touch()
    monkeypatch.setattr(garden, "default_repos", lambda _n: repos)
    monkeypatch.setattr(
        garden_repos,
        "scan_repo",
        lambda r, _e, **_k: RepoScan([f"{r.name}: sprawl 1 fail, 0 warn"]),
    )
    woken: list[str] = []

    def wake_desk(name: str, _why: str) -> str:
        woken.append(name)
        return "started"

    monkeypatch.setattr(desk_hook, "wake", wake_desk)
    assert cli.main(["garden", "--since", "24h"]) == 0
    (notice,) = handoffs.list_handoffs("alpha", inbox=True)
    assert "alpha-app: sprawl 1 fail, 0 warn" in notice.message
    assert handoffs.list_handoffs("paused", inbox=True) == []
    assert handoffs.list_handoffs("oversee", inbox=True) == []
    assert woken == ["alpha"]

    assert cli.main(["garden", "--since", "24h"]) == 0
    assert len(handoffs.list_handoffs("alpha", inbox=True)) == 1
    assert woken == ["alpha"]
