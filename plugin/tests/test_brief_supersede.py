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


X_KEY = "ready-work:alpha:fd15facb6963"
Y_KEY = "ready-work:alpha:ef86756e004e"


def _receipt(key: str, now: float, division: str = "alpha") -> briefs.Brief:
    item = briefs.BriefInput(
        division, f"Ready-work check {now}", f"{key}\nnote {now}", "decision"
    )
    return briefs.add_brief(item, now=now)


def _stored(brief: briefs.Brief) -> tuple[float | None, str | None]:
    found = briefs.list_briefs(include_resolved=True)
    (row,) = [b for b in found if b.id == brief.id]
    return row.resolved, row.merged_into


def test_ready_work_retires_only_matching_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    a = _receipt(X_KEY, 1.0)
    b = _receipt(Y_KEY, 2.0)
    assert _stored(a) == (None, None)
    c = _receipt(X_KEY, 3.0)
    assert _stored(a) == (3.0, c.id)
    assert {row.id for row in briefs.list_briefs()} == {b.id, c.id}


def test_keyless_ready_work_is_retired_by_any_newer_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    legacy = _ready("Ready-work check old", 1.0)
    keyed = _receipt(X_KEY, 2.0)
    assert _stored(legacy) == (2.0, keyed.id)
    later = _ready("Ready-work check keyless", 3.0)
    assert {row.id for row in briefs.list_briefs()} == {keyed.id, later.id}


def test_other_division_key_counts_as_keyless(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    beta_key = "ready-work:beta:fd15facb6963"
    theirs = _receipt(beta_key, 1.0, division="beta")
    foreign = _receipt(beta_key, 2.0)
    assert foreign.ready_work_key is None
    mine = _receipt(X_KEY, 3.0)
    assert _stored(foreign) == (3.0, mine.id)
    assert _stored(theirs) == (None, None)


def test_digest_keeps_newest_receipt_per_fingerprint() -> None:
    def row(bid: str, key: str, created: float) -> briefs.Brief:
        title = f"Ready-work check {bid}"
        return briefs.Brief(bid, "alpha", title, key, "decision", created)

    stored = [row("x-old", X_KEY, 1.0), row("y", Y_KEY, 2.0), row("x-new", X_KEY, 3.0)]
    md = brief_garden_digest.render_garden_markdown("d", "24h", stored, [], {})
    assert "Ready-work check x-new** (+1 earlier) (x-new)" in md
    assert "Ready-work check y** (y)" in md
    assert "x-old" not in md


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
