"""Sprawl debt detection and stable handoff rendering without live queue writes."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    division_ready,
    divisions,
    garden,
    garden_repos,
    handoffs,
    handoffs_deliver,
    paths,
)
from agent_ops.commands import CommandResult
from agent_ops.garden_scan import GardenScope
from agent_ops.garden_sprawl import RefactorHandoff, refactor_handoff

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


_TODAY = date(2026, 12, 15)
_EDGE = "agent_ops.source -> agent_ops.target : plugin/scripts/target.py"


def _config(repo: Path, cap: int | None = None) -> None:
    config = "[[module]]\nname = 'agent_ops.source'\n"
    if cap is not None:
        config += f"[guardrails]\nmax_accepted = {cap}\n"
    _ = (repo / "agent-practice-sprawl.toml").write_text(config, encoding="utf-8")


def _baseline(repo: Path, sections: dict[str, object]) -> Path:
    path = repo / ".agent-practice-sprawl/baseline.json"
    path.parent.mkdir(exist_ok=True)
    _ = path.write_text(
        json.dumps({"sections": sections, "version": 1}), encoding="utf-8"
    )
    return path


def _scan(
    repo: Path, *, today: date = _TODAY, report: str | None = None
) -> tuple[RefactorHandoff, ...]:
    item = refactor_handoff(repo, today=today, check_json=report)
    return (item,) if item is not None else ()


def test_a_clean_repo_is_still_reported_to_intake(tmp_path: Path) -> None:
    _config(tmp_path)

    item = refactor_handoff(tmp_path, today=_TODAY, check_json=None, keep_cleared=True)

    assert item is not None
    assert item.rules == ()


def test_unconfigured_and_unseeded_repos(tmp_path: Path) -> None:
    assert _scan(tmp_path) == ()
    _config(tmp_path, cap=0)
    assert _scan(tmp_path) == ()


@pytest.mark.parametrize(
    ("days", "priority"),
    [
        (90, "low"),
        (15, "low"),
        (14, "normal"),
        (8, "normal"),
        (7, "high"),
        (0, "high"),
        (-1, "high"),
    ],
)
def test_expiry_priority(tmp_path: Path, days: int, priority: str) -> None:
    _config(tmp_path)
    expiry = (_TODAY + timedelta(days=days)).isoformat()
    _ = _baseline(
        tmp_path,
        {"edges": {_EDGE: {"value": 1, "accepted": "2026-12-01", "expires": expiry}}},
    )
    (item,) = _scan(tmp_path)
    assert item.priority == priority
    assert _EDGE in item.message
    assert expiry in item.message


def test_includes_non_edges_and_legacy_expiry_metadata(tmp_path: Path) -> None:
    _config(tmp_path)
    _ = _baseline(
        tmp_path,
        {
            "edges": {
                _EDGE: {"value": 1, "expires": "2027-02-20", "reason": "legacy grant"}
            },
            "functions": {"a.py::long": {"value": 90, "accepted": "2026-11-01"}},
            "smells": {
                "a.py:12": {"value": 1},
                "a.py:15": {"value": 1, "expires": "2027-02-20"},
            },
        },
    )
    (item,) = _scan(tmp_path)
    assert "Accepted baseline entries: 2." in item.message
    assert "legacy grant" in item.message
    assert "functions/a.py::long" in item.message
    assert "No expiry is recorded" in item.message
    assert item.priority == "low"


@pytest.mark.parametrize(
    ("cap", "count", "expected"),
    [
        (None, 15, "low"),
        (None, 16, "normal"),
        (5, 3, "normal"),
        (5, 5, "high"),
        (5, 6, "high"),
        (0, 1, "high"),
    ],
)
def test_cap_uses_sprawl_acceptance_count(
    tmp_path: Path, cap: int | None, count: int, expected: str
) -> None:
    _config(tmp_path, cap)
    accepted = {"value": 1, "accepted": "2026-11-01", "expires": "2027-02-20"}
    _ = _baseline(
        tmp_path,
        {
            "edges": {
                **{str(index): accepted for index in range(count)},
                "legacy": {"expires": "2027-02-20"},
            },
            "exceptions": {"separate cap": accepted},
        },
    )
    (item,) = _scan(tmp_path)
    assert item.priority == expected
    assert f"{count} of {20 if cap is None else cap}" in item.message
    assert f"Accepted baseline entries: {count + 1}." in item.message


def test_dedup_key_survives_priority_and_order_changes(tmp_path: Path) -> None:
    _config(tmp_path)
    entry = {"accepted": "2026-12-01", "expires": "2027-01-01"}
    _ = _baseline(tmp_path, {"edges": {"second": entry, "first": entry}})
    (before,) = _scan(tmp_path)
    _ = _baseline(tmp_path, {"edges": {"first": entry, "second": entry}})
    assert _scan(tmp_path) == (before,)
    _ = _baseline(tmp_path, {"edges": {"second": entry}})
    (after,) = _scan(tmp_path, today=date(2026, 12, 30))
    assert after.dedup_key == before.dedup_key
    assert after.priority == "high"
    assert "Accepted baseline entries: 1." in after.message


def test_only_actionable_redesign_findings_make_handoffs(tmp_path: Path) -> None:
    _config(tmp_path)
    due = {
        "kind": "redesign-due",
        "identity": "agent_ops.source",
        "severity": "fail",
        "detail": "budget_lines raised on 2026-10-01 and 2026-10-31, within 30 days: redesign due",
    }
    report = json.dumps(
        {
            "findings": [
                due,
                due,
                {**due, "identity": "history", "severity": "warn"},
                {
                    **due,
                    "identity": "docs/plans/refactor.md",
                    "detail": "malformed approval line",
                },
                {**due, "kind": "redesign-approval"},
            ]
        }
    )
    (item,) = _scan(tmp_path, report=report)
    assert "Pending redesigns: 1." in item.message
    assert item.priority == "high"
    assert "2026-10-31" in item.message
    assert "agent_ops.source" in item.message


def test_malformed_input_is_visible(tmp_path: Path) -> None:
    _config(tmp_path)
    with pytest.raises(ValueError, match="findings array"):
        _ = _scan(tmp_path, report="{}")
    _ = _baseline(tmp_path, {"edges": []})
    with pytest.raises(ValueError, match="edges must be an object"):
        _ = _scan(tmp_path)


def test_garden_sprawl_intake_delivers_and_refreshes_the_same_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_PROJECTS_ROOT", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    config = tmp_path / "config/agent-ops/config.toml"
    config.parent.mkdir(parents=True)
    primary = tmp_path / "alpha-alias"
    alias = tmp_path / "beta-alias"
    (primary / ".git").mkdir(parents=True)
    (alias / ".git").mkdir(parents=True)
    config.write_text(
        '[divisions.alpha]\nshort = "a"\nrepo_prefixes = ["alpha-"]\n'
        '[divisions.beta]\nshort = "b"\nrepo_prefixes = ["beta-"]\n'
        f"[sidecars.primary]\nrepo = '{primary}'\ndir = '{tmp_path / 'alpha-app'}'\n"
        f"[sidecars.shared]\nrepo = '{alias}'\ndir = '{tmp_path / 'alpha-app'}'\n",
        encoding="utf-8",
    )
    alpha, beta, standalone = (
        tmp_path / name for name in ("alpha-app", "beta-app", "unowned")
    )
    for repo in (alpha, beta, standalone):
        (repo / ".git").mkdir(parents=True)
        _config(repo, cap=400)
        _baseline(
            repo,
            {
                "edges": {
                    f"edge-{i:03}": {
                        "accepted": "2026-12-01",
                        "expires": "2027-01-01" if i == 313 else "2027-03-01",
                    }
                    for i in range(314)
                }
            },
        )
    checked: list[Path] = []

    def fake_exec(argv: Sequence[str], cwd: Path | None) -> CommandResult:
        if argv[0] != "agent-practice-sprawl":
            return CommandResult(0)
        assert list(argv[1:]) == ["check", "--no-update", "--format", "json"]
        assert cwd is not None
        checked.append(cwd)
        if cwd == beta:
            return CommandResult(127, "", "Sprawl unavailable")
        due = {
            "kind": "redesign-due",
            "severity": "fail",
            "identity": "agent_ops.source",
            "detail": "Redesign is due.",
        }
        return CommandResult(1, json.dumps({"findings": [due]}))

    now = datetime(2026, 12, 15, tzinfo=UTC).timestamp()
    loaded = divisions.load_divisions()
    scope = GardenScope(
        "2026-12-15",
        now,
        now - 86400,
        loaded,
        loaded["alpha"],
        (alpha, beta, standalone),
        frozenset({"alpha"}),
    )
    assert not paths.state_dir().exists()
    scans = {item.repo: item for item in garden_repos.collect_repos(scope, fake_exec)}
    assert isinstance(scans[alpha].debt, RefactorHandoff)
    assert scans[beta].debt is None
    assert not paths.state_dir().exists()
    checked.clear()
    opts = garden.GardenOptions(prune=True)
    digest = garden.run_garden(opts, now=now, exec_fn=fake_exec)
    assert sorted(checked) == [alpha, beta]
    assert "beta-app: Sprawl check unavailable (exit 127)" in digest.findings
    queued = [h for h in handoffs.list_handoffs() if not h.inbox]
    filed = {
        item.title.split()[-3]: item for item in queued if item.division == "alpha"
    }
    assert sorted(filed) == ["accepted-debt", "redesign-due"]
    (beta_item,) = [h for h in queued if h.division == "beta"]
    assert len(queued) == 3
    accepted = filed["accepted-debt"].message
    assert filed["redesign-due"].priority == "high"
    assert "Accepted baseline entries: 314." in accepted
    assert "Pending redesigns: 1." in filed["redesign-due"].message
    assert accepted.index("edge-313") < accepted.index("edge-000")
    assert "edge-003" in accepted
    assert "edge-004" not in accepted
    assert beta_item.priority == "low"
    assert "accepted-debt in beta" in beta_item.title

    scoped = garden.GardenOptions(repos=(alias,), division="b")
    _ = garden.run_garden(scoped, now=now, exec_fn=fake_exec)
    assert len([h for h in handoffs.list_handoffs() if not h.inbox]) == 3

    delivered, failed = handoffs_deliver.deliver_pending(division="beta", now=now)
    assert not failed
    assert [h.id for h in delivered] == [beta_item.id]
    for item in filed.values():
        _ = handoffs.mark_done(item.id, now=now)
    loaded = divisions.load_divisions()

    for days, priority in ((3, "normal"), (10, "high"), (11, "high")):
        later = now + days * 86400
        _ = garden.run_garden(opts, now=later, exec_fn=fake_exec)
        refreshed = handoffs.find_handoff(beta_item.id)
        assert refreshed is not None
        assert (refreshed.priority, refreshed.created, refreshed.delivered) == (
            priority,
            now,
            now,
        )
        assert [i.id for i in handoffs.list_handoffs() if not i.inbox] == [beta_item.id]
        ready = division_ready.ready_work_items(
            loaded["beta"], loaded, division_ready.ReadyScope(paths.state_dir(), later)
        )
        assert any(
            beta_item.id in line and f"[{priority} priority]" in line for line in ready
        )


def test_dedup_key_is_the_main_checkout_for_a_linked_worktree(
    tmp_path: Path,
) -> None:
    main = tmp_path / "repo"
    main.mkdir()
    git = ("git", "-C", str(main))
    subprocess.run((*git, "init", "-q", "-b", "master"), check=True)
    subprocess.run(
        (
            *git,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "init",
        ),
        check=True,
    )
    worktree = tmp_path / "dispatch-d-20261220-0000-abcd"
    subprocess.run((*git, "worktree", "add", "-q", str(worktree)), check=True)
    for repo in (main, worktree):
        _config(repo)
        entry = {"accepted": "2026-12-01", "expires": "2027-01-01"}
        _ = _baseline(repo, {"edges": {_EDGE: entry}})

    (main_item,) = _scan(main)
    worktree_item = refactor_handoff(
        worktree, today=_TODAY, check_json=None, canonical=main
    )
    assert worktree_item is not None
    assert worktree_item.dedup_key == main_item.dedup_key
