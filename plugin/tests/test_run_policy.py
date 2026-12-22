"""Tests for Run policy, delegated approval, research units, and base_ref."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import claims, integration, ledger, units
from agent_ops.commands import CommandResult
from agent_ops.run_policy import (
    RunPolicy,
    can_auto_approve_addition,
    from_dict,
    parse_run_policy,
    to_dict,
)

FIXTURES = Path(__file__).parent / "fixtures"

if TYPE_CHECKING:
    from collections.abc import Sequence


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    return repo


def _runner(argv: Sequence[str]) -> CommandResult:
    done = subprocess.run(["git", *argv], check=False, capture_output=True, text=True)
    return CommandResult(done.returncode, done.stdout, done.stderr)


def test_parse_run_policy_and_disabled_sentinel() -> None:
    assert parse_run_policy(["", "prose without key"]) is None
    parsed = parse_run_policy(
        [
            "- allow_proposed_up_to_rev: 0",
            "- allow_proposed_research: yes",
            "- max_workers: 3",
            "- max_t3_consults: 2",
            "- backlog_paths: docs/issues, docs/feature-requests",
            "- backlog_cmd: `just backlog`",
            "- hard_stops: push, adr",
        ]
    )
    assert parsed is not None
    assert parsed.allow_proposed_up_to_rev == 0
    assert can_auto_approve_addition(parsed, 0, "build")
    assert not can_auto_approve_addition(parsed, 1, "build")
    assert can_auto_approve_addition(parsed, 5, "research")
    assert from_dict(to_dict(parsed)) == parsed

    disabled = parse_run_policy(
        ["- allow_proposed_up_to_rev: none", "- allow_proposed_research: no"]
    )
    assert disabled is not None
    assert disabled.allow_proposed_up_to_rev is None
    assert not can_auto_approve_addition(disabled, 0, "build")
    assert not can_auto_approve_addition(disabled, 1, "research")
    with pytest.raises(ValueError, match="unknown key"):
        _ = parse_run_policy(["- mystery_key: 1"])
    with pytest.raises(ValueError, match="positive integer"):
        _ = parse_run_policy(["- max_workers: 0"])


def test_legacy_approval_json_loads_with_matching_sha(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    legacy_units = {
        "run": "r-20261206-0001-aaaa",
        "plan": "plan.md",
        "plan_sha": "abc",
        "integrator_paths": [],
        "units": [
            {
                "id": "core",
                "title": "Core",
                "modules": ["unassigned"],
                "depends_on": [],
                "skeleton": True,
                "check": ["true"],
                "status": "todo",
            }
        ],
    }
    sha = hashlib.sha256(json.dumps(legacy_units, sort_keys=True).encode()).hexdigest()
    approval_file = units.approval_path("r-20261206-0001-aaaa")
    approval_file.parent.mkdir(parents=True, exist_ok=True)
    approval_file.write_text(
        json.dumps(
            {
                "time": 100.0,
                "plan_sha": "abc",
                "prompt": "initial units init",
                "units": legacy_units,
                "units_sha": sha,
                "skeleton_ack": None,
            }
        )
    )
    loaded = units.load_approval("r-20261206-0001-aaaa")
    assert loaded is not None
    assert loaded.units.run_policy is None
    assert (
        loaded.units.units[0].tier,
        loaded.units.units[0].mode,
        loaded.units.units[0].irreversibility,
    ) == ("T2-build", "build", 1)


def test_legacy_approval_without_thrash_defaults_still_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    source = FIXTURES / "approval-legacy-run-policy.json"
    payload = json.loads(source.read_text())
    run_id = str(payload["units"]["run"])
    approval_file = units.approval_path(run_id)
    approval_file.parent.mkdir(parents=True, exist_ok=True)
    _ = approval_file.write_bytes(source.read_bytes())
    loaded = units.load_approval(run_id)
    assert loaded is not None
    assert loaded.units_sha == payload["units_sha"]
    policy = loaded.units.run_policy
    assert policy is not None
    assert policy.max_workers == 1
    stored_units = payload["units"]
    stored_units["run_policy"]["max_workers"] = 2
    payload["units"] = stored_units
    _ = approval_file.write_text(json.dumps(payload))
    assert units.load_approval(run_id) is None


def test_run_policy_addition_with_config_writes_needs_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, run_id = _init_repo(tmp_path), "r-20261206-0006-ffff"
    plan = repo / "plan.md"
    base = (
        "# Plan\n\n## Run policy\n\n- allow_proposed_up_to_rev: 2\n\n"
        "## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | irreversibility | config_writes |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| skel | Skeleton | unassigned | - | yes | `true` | 1 | - |\n"
    )
    plan.write_text(base)
    _ = units.init_units(plan, run_id, now=100.0)
    approved = units.load_approval(run_id)
    assert approved is not None

    plan.write_text(
        base + "| a | A | unassigned | skel | no | `true` | 1 | settings/tool.toml |\n"
    )
    _ = units.init_units(plan, run_id, now=110.0)
    state = units.plan_state(repo, run_id)
    assert state.approval is not None
    assert state.approval.plan_sha == approved.plan_sha
    assert "waiting for the owner's confirmation" in state.held


def test_additive_run_policy_auto_approval_and_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, run_id = _init_repo(tmp_path), "r-20261206-0002-bbbb"
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Run policy\n\n"
        "- allow_proposed_up_to_rev: 2\n- allow_proposed_research: yes\n\n"
        "## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | tier | mode | irreversibility |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| skel | Skeleton | unassigned | - | yes | `true` | T2-build | build | 1 |\n"
    )
    _, initial = units.init_units(plan, run_id, now=100.0)
    assert initial.run_policy == RunPolicy(
        allow_proposed_up_to_rev=2, allow_proposed_research=True
    )
    assert units.plan_state(repo, run_id).held == ""

    plan.write_text(
        plan.read_text()
        + "| extra | Extra | unassigned | skel | no | `true` | T2-light | build | 2 |\n"
    )
    _, revised = units.init_units(plan, run_id, now=200.0)
    assert len(revised.units) == 2
    assert units.plan_state(repo, run_id).held == ""
    folder = units.units_dir(repo, run_id)
    assert folder is not None
    assert any(
        e.kind == "policy-added" and e.fields.get("unit") == "extra"
        for e in ledger.read(folder)
    )

    approved = plan.read_text()
    plan.write_text(
        approved.replace("# Plan\n", "# Plan\n\nGuarantee remote writes.\n")
        + "| harmless | Harmless | unassigned | skel | no | `true` | T2-light | build | 1 |\n"
    )
    _ = units.init_units(plan, run_id, now=250.0)
    assert "waiting for the owner's confirmation" in units.plan_state(repo, run_id).held

    plan.write_text(
        approved
        + "| risky | Risky | unassigned | skel | no | `true` | T3 | build | 3 |\n"
    )
    _ = units.init_units(plan, run_id, now=300.0)
    assert "waiting for the owner's confirmation" in units.plan_state(repo, run_id).held


def test_run_policy_rejects_self_escalation_edits_and_invalidates_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, run_id = _init_repo(tmp_path), "r-20261206-0005-eeee"
    plan = repo / "plan.md"
    base_plan = (
        "# Plan\n\n## Run policy\n\n- allow_proposed_up_to_rev: 2\n\n"
        "## Integrator paths\n\n- `README.md`\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | irreversibility |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| skel | Skeleton | unassigned | - | yes | `true` | 1 |\n"
    )
    plan.write_text(base_plan)
    _ = units.init_units(plan, run_id, now=100.0)
    units.record_done(run_id, "skel", ["true"], 110.0)
    _ = units.set_status(repo, run_id, "skel", "done")

    # M5: raising Run policy ceiling holds for owner.
    plan.write_text(
        base_plan.replace("rev: 2", "rev: 3")
        + "| a | A | unassigned | skel | no | `true` | 1 |\n"
    )
    _ = units.init_units(plan, run_id, now=120.0)
    assert "waiting for the owner's confirmation" in units.plan_state(repo, run_id).held

    # M6: editing an existing unit while adding a new one holds for owner.
    plan.write_text(
        base_plan.replace("Skeleton", "Edited")
        + "| a | A | unassigned | skel | no | `true` | 1 |\n"
    )
    _ = units.init_units(plan, run_id, now=130.0)
    assert "waiting for the owner's confirmation" in units.plan_state(repo, run_id).held

    # M7: changing Integrator paths holds for owner.
    plan.write_text(
        base_plan.replace("`README.md`", "`OTHER.md`")
        + "| a | A | unassigned | skel | no | `true` | 1 |\n"
    )
    _ = units.init_units(plan, run_id, now=140.0)
    assert "waiting for the owner's confirmation" in units.plan_state(repo, run_id).held

    # M4: changing irreversibility invalidates prior done status.
    plan.write_text(base_plan.replace("| 1 |", "| 2 |"))
    _, changed = units.init_units(plan, run_id, now=150.0)
    assert changed.units[0].status == "todo"
    assert "skel" not in units.load_done(run_id, units.load_approval(run_id))

    # M8: research unit naming an unknown module is still rejected.
    plan.write_text(
        "# Plan\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | mode |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| bad | Bad | nonexistent | - | yes | `true` | research |\n"
    )
    with pytest.raises(ValueError, match="Unknown modules"):
        _ = units.init_units(plan, run_id, now=160.0)


def test_researcher_unit_bypasses_worker_cap_and_satisfies_deps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, run_id = _init_repo(tmp_path), "r-20261206-0003-cccc"
    plan = repo / "plan.md"
    plan.write_text(
        "# Plan\n\n## Units\n\n"
        "| id | title | modules | depends_on | skeleton | check | mode |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| recon | Recon | - | - | yes | `true` | research |\n"
        "| build | Build | unassigned | recon | no | `true` | build |\n"
    )
    _ = units.init_units(plan, run_id, now=100.0)
    approval = units.load_approval(run_id)
    assert approval is not None
    got = claims.claim(
        repo,
        run_id,
        "recon",
        "sess-r",
        str(repo),
        "main",
        110.0,
        base=_git(repo, "rev-parse", "HEAD"),
        max_workers=0,
        merged=frozenset(),
    )
    assert isinstance(got, claims.Claim)
    units.record_done(run_id, "recon", ["true"], 120.0)
    _ = units.set_status(repo, run_id, "recon", "done")
    reloaded = units.load_units(repo, run_id)
    assert reloaded is not None
    assert units.claimable(
        reloaded, 130.0, approval, merged=frozenset(), done=frozenset({"recon"})
    ) == ["build"]

    # M9: live researcher claim does not consume a writable worker's max_workers=1 slot.
    wt = tmp_path / "wt-build"
    _git(repo, "worktree", "add", "-b", "run/build", str(wt))
    got_worker = claims.claim(
        repo,
        run_id,
        "build",
        "sess-w",
        str(wt),
        "run/build",
        140.0,
        base=_git(repo, "rev-parse", "HEAD"),
        max_workers=1,
        merged=frozenset(),
    )
    assert isinstance(got_worker, claims.Claim)


def test_ensure_integration_base_ref_and_conflict_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _init_repo(tmp_path)
    first_sha = _git(repo, "rev-parse", "HEAD")
    (repo / "README.md").write_text("second\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "second")
    second_sha = _git(repo, "rev-parse", "HEAD")

    info = integration.ensure_integration(
        repo, "r-20261206-0004-dddd", _runner, base_ref=first_sha
    )
    assert info.base == first_sha
    assert (
        integration.ensure_integration(
            repo, "r-20261206-0004-dddd", _runner, base_ref=first_sha
        ).base
        == first_sha
    )
    with pytest.raises(integration.IntegrationError, match="already recorded"):
        _ = integration.ensure_integration(
            repo, "r-20261206-0004-dddd", _runner, base_ref=second_sha
        )
