"""Check that a run unit's merge meets the same gates as a dispatch's merge."""

from __future__ import annotations

from typing import TYPE_CHECKING

from _unit_integration_helpers import (
    NOW,
    PLAN,
    finish,
    git,
    make_run,
    status_of,
    work,
)
from _unit_integration_helpers import state as state
from agent_ops import dispatch_worktree, merge_holds
from agent_ops.integrate import integrate
from agent_ops.verification_links import active_links

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_CONTRACT = PLAN + "\n## Acceptance contract\n\n```toml\n{units}```\n"


def _contract(path: str) -> str:
    """Give the plan's four units one path check each; only unit a's varies."""
    rows = {"a": path, "b": "pyproject.toml", "c": "pyproject.toml"}
    rows["d"] = "pyproject.toml"
    units = "".join(
        f'[[unit]]\nid = "{unit}"\ncheck = [{{ kind = "path", path = "{target}" }}]\n'
        for unit, target in rows.items()
    )
    return _CONTRACT.format(units=units)


def _enforce(tmp_path: Path) -> None:
    path = tmp_path / "config/agent-ops/config.toml"
    path.parent.mkdir(parents=True)
    _ = path.write_text('[rules]\nplan-unit = "enforce"\n', encoding="utf-8")


def test_run_unit_missing_its_check_is_held_and_backed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enforce(tmp_path)
    setup = make_run(tmp_path, monkeypatch, plan=_contract("src/core/promised.py"))
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    before = git(setup.repo, "rev-parse", setup.integration)
    finish(setup, "a")

    [held] = integrate(setup.repo, setup.run, [], now=NOW)

    assert (held.unit, held.outcome) == ("a", "waiting")
    [hold] = merge_holds.load_holds()
    assert hold.reason == "plan-unit"
    assert "src/core/promised.py" in hold.detail
    assert "receipt v-" in hold.detail
    assert git(setup.repo, "rev-parse", setup.integration) == before
    assert active_links() == ()


def test_run_unit_passing_its_check_merges_and_is_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enforce(tmp_path)
    setup = make_run(tmp_path, monkeypatch, plan=_contract("src/core/promised.py"))
    _ = work(setup, "a", {"src/core/promised.py": "core\n"})
    finish(setup, "a")

    [merged] = integrate(setup.repo, setup.run, [], now=NOW)

    assert merged.outcome == "merged"
    [link] = active_links()
    assert (link.unit, link.commit, link.dispatch) == ("a", merged.commit, setup.run)


def test_run_unit_failing_scoped_evidence_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    recipes = "".join(
        f'{name} = ["false"]\n'
        for name in ("docs", "localized_checks", "localized_test_prefix", "full")
    )
    _ = (setup.repo / "agent-ops-verification.toml").write_text(
        f"version = 1\nenabled = true\n\n[recipes]\n{recipes}", encoding="utf-8"
    )
    _ = git(setup.repo, "add", "-A")
    _ = git(setup.repo, "commit", "-qm", "policy")
    _ = work(setup, "a", {"src/core/a.py": "core v2\n"})
    before = git(setup.repo, "rev-parse", setup.integration)
    finish(setup, "a")

    [blocked] = integrate(setup.repo, setup.run, [], now=NOW)

    assert blocked.outcome == "blocked"
    assert "scoped verification failed" in blocked.reason
    assert status_of(setup, "a") == "blocked"
    assert git(setup.repo, "rev-parse", setup.integration) == before


def test_worker_prompt_names_the_claimed_units() -> None:
    made = dispatch_worktree.DispatchWorktree(
        "d", "ap", "/r", "/w", "b", "a", "g", 0.0, plan_links=(("p.md", "u1"),)
    )
    note = dispatch_worktree.build_note(made)
    assert "--plan p.md --unit u1" in note
    assert "agent-ops verify --base a --candidate HEAD --run" in note
